# SPDX-License-Identifier: Apache-2.0

"""
@file call_chain_ledger.py
@brief Call-Chain Memory Ledger — pure domain analytics, no UI dependencies.

Builds a per-thread call-chain tree that aggregates allocation and
deallocation data across the entire trace.  The tree is the data model
behind the "Call-Chain Memory Ledger" tab (Tab 3) of the Heap Profiler.

Design goals:
  - O(N·D + F + nodes) single-pass build.
  - __slots__ on LedgerNode — integer counters only, no per-allocation objects
    stored in the tree.
  - Symbol-keyed aggregation: when a resolver is supplied, children are keyed
    by resolved function name so that the same function called from N different
    call-sites produces ONE node (not N duplicate siblings).  Without a
    resolver the raw PC is used as the key (same behaviour as before).
  - Thread-scoped releaser lookup: _pc_to_nodes is keyed by (tid, symbol_key)
    so a free in thread B can never be mis-attributed to a node in thread A.
  - Backward compatible: if the trace has no free-site attribution data
    (old firmware), the tree is built with owner-view only.

Terminology:
  owner view   — "who is holding memory?" — alloc_incl, freed_incl, outstanding_incl
  releaser view — "who releases memory?"  — released_self, released_cnt_self

The frames[] list in AllocRecord is innermost-first (Frame 0 = allocation
site, Frame N = outermost / thread entry).  The tree is built outermost-first
so the root's first child is the top-level function that started running when
the thread began.
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional, Set, Tuple


# ── Sentinel ──────────────────────────────────────────────────────────────────
_SEQ_NONE = 0x00FFFFFF   # matches ZT_SEQ_NONE in the firmware


# ── LedgerNode ────────────────────────────────────────────────────────────────

class LedgerNode:
    """
    One node in the per-thread call-chain tree.

    Each node represents a unique function (identified by its resolved symbol
    name when a resolver is available, or by raw PC otherwise) at a specific
    depth in the call chain.  The root node (pc=0) is a synthetic per-thread
    root.

    All counters are integers — no floating-point, no per-allocation objects.
    Inclusive values are computed once by _roll_up() and cached.
    """
    __slots__ = (
        'pc',             # primary PC (first seen for this symbol)
        'pcs',            # set of all PCs that map to this node (for detail panel)
        'symbol_key',     # dict key used in parent.children (str name or int pc)
        'name',           # resolved symbol name (set by build or UI after addr2line)
        'parent',
        'children',       # {symbol_key: LedgerNode}
        # ── self (this node only, not children) ──────────────────────────────
        'alloc_self',         # bytes k_malloc'd at this exact call path
        'alloc_cnt_self',     # number of k_malloc calls at this exact path
        'freed_self',         # bytes of MY allocations later released (by anyone)
        'released_self',      # bytes this node released via k_free (any owner)
        'released_cnt_self',  # number of k_free calls at this node
        # ── inclusive (self + all descendants) — filled by _roll_up() ────────
        '_alloc_incl',
        '_alloc_cnt_incl',
        '_freed_incl',
        '_released_incl',
        '_released_cnt_incl',
        '_rolled_up',
        # ── cross-chain detail ────────────────────────────────────────────────
        'cross_frees',    # list of (ts, seq, freed_size, owner_node) — frees I performed
    )

    def __init__(self, pc: int, parent: Optional['LedgerNode'] = None,
                 symbol_key: Any = None) -> None:
        self.pc                  = pc
        self.pcs: Set[int]       = {pc} if pc != 0 else set()
        self.symbol_key          = symbol_key if symbol_key is not None else pc
        self.name                = f'0x{pc:08x}' if pc != 0 else '<root>'
        self.parent              = parent
        self.children: Dict[Any, 'LedgerNode'] = {}

        self.alloc_self          = 0
        self.alloc_cnt_self      = 0
        self.freed_self          = 0
        self.released_self       = 0
        self.released_cnt_self   = 0

        self._alloc_incl         = 0
        self._alloc_cnt_incl     = 0
        self._freed_incl         = 0
        self._released_incl      = 0
        self._released_cnt_incl  = 0
        self._rolled_up          = False

        self.cross_frees: List[tuple] = []   # (ts, seq, freed_size, owner_node)

    def get_or_create_child(self, pc: int, symbol_key: Any) -> 'LedgerNode':
        """Get or create a child node keyed by symbol_key.

        If the child already exists (same function, different call-site PC),
        the new PC is added to node.pcs so the detail panel can show all
        contributing call-sites.
        """
        node = self.children.get(symbol_key)
        if node is None:
            node = LedgerNode(pc, parent=self, symbol_key=symbol_key)
            self.children[symbol_key] = node
        else:
            node.pcs.add(pc)
        return node

    # ── Inclusive accessors (read after _roll_up()) ───────────────────────────

    @property
    def alloc_incl(self) -> int:
        return self._alloc_incl

    @property
    def alloc_cnt_incl(self) -> int:
        return self._alloc_cnt_incl

    @property
    def freed_incl(self) -> int:
        return self._freed_incl

    @property
    def outstanding_incl(self) -> int:
        return max(0, self._alloc_incl - self._freed_incl)

    @property
    def outstanding_self(self) -> int:
        return max(0, self.alloc_self - self.freed_self)

    @property
    def released_incl(self) -> int:
        return self._released_incl

    @property
    def released_cnt_incl(self) -> int:
        return self._released_cnt_incl

    def __repr__(self) -> str:
        return (
            f'LedgerNode(key={self.symbol_key!r}, '
            f'alloc={self.alloc_self}, outstanding={self.outstanding_self})'
        )


# ── CallChainLedger ───────────────────────────────────────────────────────────

class CallChainLedger:
    """
    Per-thread call-chain tree built from AllocRecord objects and free-site
    attribution events.

    Usage:
        ledger = CallChainLedger.build(records, free_events, resolver=resolver)
        root   = ledger.root_for_thread(tid)
        # root.children contains the top-level functions
    """

    def __init__(self) -> None:
        # {tid: LedgerNode(pc=0)}  — synthetic per-thread root nodes
        self._roots: Dict[int, LedgerNode] = {}
        # {seq: (LedgerNode, size)} — for free-side attribution
        self._seq_to_node: Dict[int, Tuple[LedgerNode, int]] = {}
        # {(tid, symbol_key): LedgerNode} — thread-scoped, one entry per node
        self._node_index: Dict[Tuple[int, Any], LedgerNode] = {}
        # Synthetic "external releasers" node per thread
        self._external_roots: Dict[int, LedgerNode] = {}
        self._has_free_attribution = False
        self._shadow_overflow_count = 0
        self._resolver = None   # stored for UI refresh after symbol resolution

    # ── Public factory ────────────────────────────────────────────────────────

    @classmethod
    def build(
        cls,
        records: list,                  # List[AllocRecord] from heap_profiler
        free_events: List[tuple],       # [(ts, seq, free_site_pc, flags), ...]
        shadow_overflow_count: int = 0,
        resolver=None,                  # optional _ElfResolver for symbol-keyed aggregation
        tid_names: Optional[Dict[int, str]] = None,  # {tid → thread_name}
    ) -> 'CallChainLedger':
        """Build the ledger from AllocRecord objects and free-site events.

        Parameters
        ----------
        records:
            List of AllocRecord objects (already built by heap_profiler._build_records).
            Each record has: seq, ts, tid, size, frames (innermost-first list of PCs).
        free_events:
            List of (ts, seq, free_site_pc, flags) tuples from the tokenizer.
            Empty list for old traces — ledger degrades to owner-view only.
        shadow_overflow_count:
            Number of shadow table overflows reported by the firmware.
        resolver:
            Optional symbol resolver (_ElfResolver).  When supplied, children
            are keyed by resolved function name so that the same function called
            from N different call-sites produces ONE aggregated node.  When None,
            raw PC is used as the key (may produce duplicate sibling rows until
            the ELF is loaded and the ledger is rebuilt).
        tid_names:
            Optional {tid: name} mapping.  When supplied, per-thread root nodes
            are labelled with the resolved thread name instead of the hex
            placeholder.  Derived from TraceData.thread_name_map by the caller.
        """
        ledger = cls()
        ledger._shadow_overflow_count = shadow_overflow_count
        ledger._has_free_attribution  = bool(free_events)
        ledger._resolver              = resolver
        ledger._tid_names             = tid_names or {}

        def _sym_key(pc: int) -> Any:
            """Return the aggregation key for a PC.

            With resolver: use the function name (strips location suffix so
            that the same function at different inlined call-sites merges).
            Without resolver: use the raw PC integer.
            """
            if resolver is None or pc == 0:
                return pc
            name = resolver.resolve(pc)
            # Strip location suffix "  (file.c:42)" to merge inlined variants
            if '  (' in name:
                name = name[:name.index('  (')].strip()
            return name if name and name != '—' else pc

        # ── Pass 1: index seq → record (O(N)) ─────────────────────────────────
        seq_index: Dict[int, object] = {}   # seq → AllocRecord
        for rec in records:
            seq_index[rec.seq] = rec

        # ── Pass 2: insert allocations into the tree (O(N·D)) ─────────────────
        for rec in records:
            root = ledger._get_or_create_root(rec.tid)

            # frames[] is innermost-first; reverse to get outermost-first
            # so the first child of root is the top-level function.
            chain = [pc for pc in reversed(rec.frames) if pc != 0]

            node = root
            for pc in chain:
                key = _sym_key(pc)
                node = node.get_or_create_child(pc, key)
                # Register in thread-scoped node index (one entry per node)
                tid_key = (rec.tid, key)
                if tid_key not in ledger._node_index:
                    ledger._node_index[tid_key] = node

            # Attribute the allocation to the innermost node (leaf of this chain)
            node.alloc_self     += rec.size
            node.alloc_cnt_self += 1

            # Store back-pointer for free attribution
            ledger._seq_to_node[rec.seq] = (node, rec.size)

        # ── Pass 3: apply free-site attribution (O(F)) ────────────────────────
        for (ts, seq, free_site_pc, flags) in free_events:
            if seq == _SEQ_NONE:
                # Block was not in the shadow table (pre-probe or overflow)
                continue

            entry = ledger._seq_to_node.get(seq)
            if entry is None:
                # Freed a block we never saw allocated (pre-probe allocation)
                continue

            owner_node, freed_size = entry

            # Owner view: mark the allocation as freed
            owner_node.freed_self += freed_size

            # Releaser view: attribute the release to the free-site PC
            if free_site_pc != 0:
                # Determine which thread owns the freed block
                tid = ledger._find_tid_for_node(owner_node)
                free_key = _sym_key(free_site_pc)
                rel_node = ledger._get_releaser_node(tid, free_site_pc, free_key)
                rel_node.released_self     += freed_size
                rel_node.released_cnt_self += 1
                rel_node.cross_frees.append((ts, seq, freed_size, owner_node))

        # ── Pass 4: inclusive roll-up (O(nodes)) ──────────────────────────────
        for root in ledger._roots.values():
            ledger._roll_up(root)
        for ext_root in ledger._external_roots.values():
            ledger._roll_up(ext_root)

        return ledger

    # ── Public accessors ──────────────────────────────────────────────────────

    def root_for_thread(self, tid: int) -> Optional[LedgerNode]:
        """Return the synthetic root node for a thread, or None."""
        return self._roots.get(tid)

    def all_thread_tids(self) -> List[int]:
        """Return all TIDs that have at least one allocation."""
        return list(self._roots.keys())

    @property
    def has_free_attribution(self) -> bool:
        """True if the trace contains perf_heap_free_ev events."""
        return self._has_free_attribution

    @property
    def shadow_overflow_count(self) -> int:
        """Number of shadow table overflows (ledger integrity indicator)."""
        return self._shadow_overflow_count

    def top_level_functions(self, tid: int) -> List[LedgerNode]:
        """Return the top-level function nodes for a thread, sorted by alloc_incl desc."""
        root = self._roots.get(tid)
        if root is None:
            return []
        return sorted(root.children.values(),
                      key=lambda n: n.alloc_incl, reverse=True)

    # ── Private helpers ───────────────────────────────────────────────────────

    def _get_or_create_root(self, tid: int) -> LedgerNode:
        root = self._roots.get(tid)
        if root is None:
            thread_name = self._tid_names.get(tid)
            if thread_name:
                label = f'\U0001f9f5 {thread_name}   [0x{tid:08x}]'
            else:
                label = f'<thread 0x{tid:08x}>'
            root = LedgerNode(pc=0, symbol_key=label)
            root.name = label
            self._roots[tid] = root
        return root

    def _get_releaser_node(
        self,
        tid: Optional[int],
        free_site_pc: int,
        free_key: Any,
    ) -> LedgerNode:
        """Find or create the node for the free-site PC.

        Strategy (thread-scoped):
          1. Look up (tid, free_key) in the thread-scoped node index.
             This is the common case: a function that frees also appears in
             some allocation chain for the same thread.
          2. Otherwise, attach under a synthetic '<external releasers>' node
             beneath the thread root.
        """
        if tid is not None:
            existing = self._node_index.get((tid, free_key))
            if existing is not None:
                return existing

        # Create under the external-releasers synthetic root for this thread
        ext_tid = tid if tid is not None else 0
        ext_root = self._external_roots.get(ext_tid)
        if ext_root is None:
            ext_root = LedgerNode(pc=0, symbol_key='<external releasers>')
            ext_root.name = '<external releasers>'
            self._external_roots[ext_tid] = ext_root

        node = ext_root.children.get(free_key)
        if node is None:
            node = LedgerNode(pc=free_site_pc, parent=ext_root, symbol_key=free_key)
            ext_root.children[free_key] = node
            # Register in node index so subsequent frees from the same function merge
            if tid is not None:
                self._node_index[(tid, free_key)] = node
        return node

    def _find_tid_for_node(self, node: Optional[LedgerNode]) -> Optional[int]:
        """Walk up to the root and find the TID by reverse-lookup."""
        if node is None:
            return None
        current = node
        while current.parent is not None:
            current = current.parent
        for tid, root in self._roots.items():
            if root is current:
                return tid
        return None

    @staticmethod
    def _roll_up(node: LedgerNode) -> None:
        """Post-order DFS to compute inclusive counters.

        Iterative implementation to avoid Python recursion limit on deep trees.
        """
        stack = [(node, False)]
        while stack:
            current, processed = stack.pop()
            if processed:
                child_alloc         = sum(c._alloc_incl         for c in current.children.values())
                child_alloc_cnt     = sum(c._alloc_cnt_incl     for c in current.children.values())
                child_freed         = sum(c._freed_incl         for c in current.children.values())
                child_released      = sum(c._released_incl      for c in current.children.values())
                child_released_cnt  = sum(c._released_cnt_incl  for c in current.children.values())

                current._alloc_incl         = current.alloc_self         + child_alloc
                current._alloc_cnt_incl     = current.alloc_cnt_self     + child_alloc_cnt
                current._freed_incl         = current.freed_self         + child_freed
                current._released_incl      = current.released_self      + child_released
                current._released_cnt_incl  = current.released_cnt_self  + child_released_cnt
                current._rolled_up          = True
            else:
                stack.append((current, True))
                for child in current.children.values():
                    stack.append((child, False))


# ── Convenience: build from TraceData + AllocRecord list ─────────────────────

def build_ledger_from_trace(
    records: list,
    trace_data,
    resolver=None,
    tid_names: Optional[Dict[int, str]] = None,
) -> CallChainLedger:
    """Build a CallChainLedger from AllocRecord list and TraceData.

    This is the entry point called by the UI tab.

    Parameters
    ----------
    records:
        List[AllocRecord] — already built by HeapProfilerPanel._build_records().
    trace_data:
        TraceData instance — provides free_site_events and shadow_overflow_events.
    resolver:
        Optional _ElfResolver.  When supplied, children are keyed by resolved
        function name (symbol-keyed aggregation).  Pass None before symbols are
        resolved; the ledger will be rebuilt automatically after resolution.
    tid_names:
        Optional {tid: name} mapping for per-thread root labels.  When None,
        the caller should derive it from TraceData.thread_name_map.
    """
    free_events = trace_data.free_site_events if trace_data is not None else []

    # Extract shadow overflow count from the last diagnostic event
    ovf_events = trace_data.shadow_overflow_events if trace_data is not None else []
    shadow_overflow = ovf_events[-1][1] if ovf_events else 0

    return CallChainLedger.build(
        records=records,
        free_events=free_events,
        shadow_overflow_count=shadow_overflow,
        resolver=resolver,
        tid_names=tid_names,
    )
