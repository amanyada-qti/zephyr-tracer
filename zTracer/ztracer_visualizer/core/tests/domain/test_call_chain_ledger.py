# SPDX-License-Identifier: Apache-2.0

"""
@file test_call_chain_ledger.py
@brief Unit tests for CallChainLedger domain analytics.

Tests cover:
  - Basic tree construction (owner view)
  - The exact A/B/C/D scenario from the design spec (35 B outstanding)
  - Free-site attribution (releaser view)
  - Cross-chain free (D frees A's allocation)
  - Backward compatibility (no free events → owner-only view)
  - Shadow overflow surfacing
  - Empty input
  - Inclusive roll-up correctness
  - External releaser node creation
"""

import sys
import os
import unittest

# Ensure the visualizer package root is on the path
_HERE = os.path.dirname(__file__)
_PKG_ROOT = os.path.abspath(os.path.join(_HERE, '..', '..', '..'))
if _PKG_ROOT not in sys.path:
    sys.path.insert(0, _PKG_ROOT)

from core.domain.analytics.call_chain_ledger import (
    CallChainLedger,
    LedgerNode,
    build_ledger_from_trace,
    _SEQ_NONE,
)


# ── Minimal AllocRecord stub ──────────────────────────────────────────────────

class _Rec:
    """Minimal AllocRecord stub for testing."""
    __slots__ = ('seq', 'ts', 'tid', 'size', 'frames', 'leaked', 'resolved_frames')

    def __init__(self, seq, ts, tid, size, frames):
        self.seq             = seq
        self.ts              = ts
        self.tid             = tid
        self.size            = size
        self.frames          = frames   # innermost-first
        self.leaked          = False
        self.resolved_frames = []


# ── Minimal TraceData stub ────────────────────────────────────────────────────

class _TraceData:
    def __init__(self, free_events=None, shadow_ovf=None):
        self._free = free_events or []
        self._ovf  = shadow_ovf  or []

    @property
    def free_site_events(self):
        return self._free

    @property
    def shadow_overflow_events(self):
        return self._ovf


# ── PC constants for readability ──────────────────────────────────────────────
PC_A = 0x40001000
PC_B = 0x40002000
PC_C = 0x40003000
PC_D = 0x40004000
PC_ENTRY = 0x40000100   # z_thread_entry (outermost)
TID_T = 0xDEAD0001


# ── Helper: build frames list (innermost-first) ───────────────────────────────

def _frames(*pcs):
    """Return a frames list in innermost-first order (as the probe emits)."""
    return list(pcs)


# ═════════════════════════════════════════════════════════════════════════════
# Test cases
# ═════════════════════════════════════════════════════════════════════════════

class TestEmptyInput(unittest.TestCase):
    def test_empty_records(self):
        ledger = CallChainLedger.build([], [])
        self.assertEqual(ledger.all_thread_tids(), [])
        self.assertIsNone(ledger.root_for_thread(TID_T))

    def test_empty_free_events(self):
        rec = _Rec(seq=1, ts=0.1, tid=TID_T, size=10,
                   frames=_frames(PC_A, PC_ENTRY))
        ledger = CallChainLedger.build([rec], [])
        self.assertFalse(ledger.has_free_attribution)
        root = ledger.root_for_thread(TID_T)
        self.assertIsNotNone(root)


class TestOwnerViewBasic(unittest.TestCase):
    """Owner view: alloc_incl, alloc_cnt_incl, outstanding_incl."""

    def test_single_allocation_no_free(self):
        # frames: innermost=PC_A, outermost=PC_ENTRY
        rec = _Rec(seq=1, ts=0.1, tid=TID_T, size=100,
                   frames=_frames(PC_A, PC_ENTRY))
        ledger = CallChainLedger.build([rec], [])
        root = ledger.root_for_thread(TID_T)

        # Root inclusive = 100 B
        self.assertEqual(root.alloc_incl, 100)
        self.assertEqual(root.outstanding_incl, 100)

        # Top-level function = PC_ENTRY (outermost)
        top = ledger.top_level_functions(TID_T)
        self.assertEqual(len(top), 1)
        entry_node = top[0]
        self.assertEqual(entry_node.pc, PC_ENTRY)
        self.assertEqual(entry_node.alloc_incl, 100)

        # PC_A is a child of PC_ENTRY
        a_node = entry_node.children.get(PC_A)
        self.assertIsNotNone(a_node)
        self.assertEqual(a_node.alloc_self, 100)
        self.assertEqual(a_node.alloc_cnt_self, 1)
        self.assertEqual(a_node.outstanding_self, 100)

    def test_two_allocations_same_path(self):
        r1 = _Rec(seq=1, ts=0.1, tid=TID_T, size=10, frames=_frames(PC_A, PC_ENTRY))
        r2 = _Rec(seq=2, ts=0.2, tid=TID_T, size=20, frames=_frames(PC_A, PC_ENTRY))
        ledger = CallChainLedger.build([r1, r2], [])
        root = ledger.root_for_thread(TID_T)
        self.assertEqual(root.alloc_incl, 30)
        self.assertEqual(root.alloc_cnt_incl, 2)

        entry_node = root.children[PC_ENTRY]
        a_node = entry_node.children[PC_A]
        self.assertEqual(a_node.alloc_self, 30)
        self.assertEqual(a_node.alloc_cnt_self, 2)

    def test_two_allocations_different_paths(self):
        r1 = _Rec(seq=1, ts=0.1, tid=TID_T, size=10, frames=_frames(PC_A, PC_ENTRY))
        r2 = _Rec(seq=2, ts=0.2, tid=TID_T, size=20, frames=_frames(PC_B, PC_ENTRY))
        ledger = CallChainLedger.build([r1, r2], [])
        root = ledger.root_for_thread(TID_T)
        self.assertEqual(root.alloc_incl, 30)

        entry_node = root.children[PC_ENTRY]
        self.assertEqual(entry_node.alloc_incl, 30)
        self.assertIn(PC_A, entry_node.children)
        self.assertIn(PC_B, entry_node.children)


class TestABCDScenario(unittest.TestCase):
    """
    The exact scenario from the design spec:

    Thread T, call chain A → B → C → D (outermost to innermost):
      A allocates 10 B  (seq=41)
      B allocates 15 B  (seq=42)
      C allocates 20 B  (seq=43)
      D allocates  5 B  (seq=44)
      D frees D's own 5 B  (seq=44)
      D frees A's 10 B     (seq=41)

    Expected outstanding: B=15 B, C=20 B → total 35 B.
    """

    def _build(self):
        # frames are innermost-first as the probe emits them
        # A → B → C → D means D is innermost (allocation site)
        # For A's allocation: A is the allocation site, ENTRY is outermost
        r_A = _Rec(seq=41, ts=0.10, tid=TID_T, size=10,
                   frames=_frames(PC_A, PC_ENTRY))
        r_B = _Rec(seq=42, ts=0.11, tid=TID_T, size=15,
                   frames=_frames(PC_B, PC_A, PC_ENTRY))
        r_C = _Rec(seq=43, ts=0.12, tid=TID_T, size=20,
                   frames=_frames(PC_C, PC_B, PC_A, PC_ENTRY))
        r_D = _Rec(seq=44, ts=0.13, tid=TID_T, size=5,
                   frames=_frames(PC_D, PC_C, PC_B, PC_A, PC_ENTRY))

        # D frees its own block (seq=44) and A's block (seq=41)
        # free_site_pc = PC_D (direct caller of k_free)
        free_events = [
            (0.14, 44, PC_D, 0),   # D frees D's own 5 B
            (0.14, 41, PC_D, 0),   # D frees A's 10 B  ← cross-chain
        ]

        return CallChainLedger.build([r_A, r_B, r_C, r_D], free_events)

    def test_total_outstanding_is_35(self):
        ledger = self._build()
        root = ledger.root_for_thread(TID_T)
        self.assertIsNotNone(root)
        # Total outstanding = 15 (B) + 20 (C) = 35 B
        self.assertEqual(root.outstanding_incl, 35,
                         f'Expected 35 B outstanding, got {root.outstanding_incl}')

    def test_total_allocated_is_50(self):
        ledger = self._build()
        root = ledger.root_for_thread(TID_T)
        self.assertEqual(root.alloc_incl, 50)

    def test_total_freed_is_15(self):
        ledger = self._build()
        root = ledger.root_for_thread(TID_T)
        # A's 10 B freed + D's 5 B freed = 15 B freed
        self.assertEqual(root.freed_incl, 15)

    def test_a_outstanding_is_zero(self):
        """A's 10 B was freed by D → A's outstanding = 0."""
        ledger = self._build()
        root = ledger.root_for_thread(TID_T)
        entry_node = root.children[PC_ENTRY]
        a_node = entry_node.children[PC_A]
        # A's own allocation (10 B) was freed
        self.assertEqual(a_node.alloc_self, 10)
        self.assertEqual(a_node.freed_self, 10)
        self.assertEqual(a_node.outstanding_self, 0)

    def test_b_outstanding_is_15(self):
        """B's 15 B was never freed → B's outstanding = 15."""
        ledger = self._build()
        root = ledger.root_for_thread(TID_T)
        entry_node = root.children[PC_ENTRY]
        a_node = entry_node.children[PC_A]
        b_node = a_node.children[PC_B]
        self.assertEqual(b_node.alloc_self, 15)
        self.assertEqual(b_node.freed_self, 0)
        self.assertEqual(b_node.outstanding_self, 15)

    def test_c_outstanding_is_20(self):
        """C's 20 B was never freed → C's outstanding = 20."""
        ledger = self._build()
        root = ledger.root_for_thread(TID_T)
        entry_node = root.children[PC_ENTRY]
        a_node = entry_node.children[PC_A]
        b_node = a_node.children[PC_B]
        c_node = b_node.children[PC_C]
        self.assertEqual(c_node.alloc_self, 20)
        self.assertEqual(c_node.freed_self, 0)
        self.assertEqual(c_node.outstanding_self, 20)

    def test_d_outstanding_is_zero(self):
        """D's 5 B was freed by itself → D's outstanding = 0."""
        ledger = self._build()
        root = ledger.root_for_thread(TID_T)
        entry_node = root.children[PC_ENTRY]
        a_node = entry_node.children[PC_A]
        b_node = a_node.children[PC_B]
        c_node = b_node.children[PC_C]
        d_node = c_node.children[PC_D]
        self.assertEqual(d_node.alloc_self, 5)
        self.assertEqual(d_node.freed_self, 5)
        self.assertEqual(d_node.outstanding_self, 0)

    def test_d_released_15_bytes(self):
        """D released 15 B total: 5 B own + 10 B of A."""
        ledger = self._build()
        root = ledger.root_for_thread(TID_T)
        entry_node = root.children[PC_ENTRY]
        a_node = entry_node.children[PC_A]
        b_node = a_node.children[PC_B]
        c_node = b_node.children[PC_C]
        d_node = c_node.children[PC_D]
        self.assertEqual(d_node.released_self, 15)
        self.assertEqual(d_node.released_cnt_self, 2)

    def test_cross_frees_on_d(self):
        """D's cross_frees list should contain 2 entries."""
        ledger = self._build()
        root = ledger.root_for_thread(TID_T)
        entry_node = root.children[PC_ENTRY]
        a_node = entry_node.children[PC_A]
        b_node = a_node.children[PC_B]
        c_node = b_node.children[PC_C]
        d_node = c_node.children[PC_D]
        self.assertEqual(len(d_node.cross_frees), 2)

    def test_has_free_attribution(self):
        ledger = self._build()
        self.assertTrue(ledger.has_free_attribution)

    def test_top_level_function_is_entry(self):
        """The top-level function should be PC_ENTRY (outermost frame)."""
        ledger = self._build()
        top = ledger.top_level_functions(TID_T)
        self.assertEqual(len(top), 1)
        self.assertEqual(top[0].pc, PC_ENTRY)


class TestBackwardCompatibility(unittest.TestCase):
    """Old traces without perf_heap_free_ev — owner-only view."""

    def test_no_free_events_owner_view_only(self):
        r = _Rec(seq=1, ts=0.1, tid=TID_T, size=50,
                 frames=_frames(PC_A, PC_ENTRY))
        ledger = CallChainLedger.build([r], [])
        self.assertFalse(ledger.has_free_attribution)
        root = ledger.root_for_thread(TID_T)
        # Outstanding = 50 (no frees)
        self.assertEqual(root.outstanding_incl, 50)
        self.assertEqual(root.freed_incl, 0)

    def test_seq_none_free_events_ignored(self):
        """Free events with seq=ZT_SEQ_NONE should be silently ignored."""
        r = _Rec(seq=1, ts=0.1, tid=TID_T, size=50,
                 frames=_frames(PC_A, PC_ENTRY))
        free_events = [(0.2, _SEQ_NONE, PC_D, 0)]
        ledger = CallChainLedger.build([r], free_events)
        root = ledger.root_for_thread(TID_T)
        # No valid free → outstanding still 50
        self.assertEqual(root.outstanding_incl, 50)


class TestShadowOverflow(unittest.TestCase):
    def test_overflow_count_surfaced(self):
        ledger = CallChainLedger.build([], [], shadow_overflow_count=7)
        self.assertEqual(ledger.shadow_overflow_count, 7)

    def test_no_overflow_by_default(self):
        ledger = CallChainLedger.build([], [])
        self.assertEqual(ledger.shadow_overflow_count, 0)


class TestMultipleThreads(unittest.TestCase):
    def test_two_threads_independent(self):
        TID_1 = 0xAAAA0001
        TID_2 = 0xBBBB0002
        r1 = _Rec(seq=1, ts=0.1, tid=TID_1, size=100, frames=_frames(PC_A, PC_ENTRY))
        r2 = _Rec(seq=2, ts=0.2, tid=TID_2, size=200, frames=_frames(PC_B, PC_ENTRY))
        ledger = CallChainLedger.build([r1, r2], [])

        self.assertIn(TID_1, ledger.all_thread_tids())
        self.assertIn(TID_2, ledger.all_thread_tids())

        root1 = ledger.root_for_thread(TID_1)
        root2 = ledger.root_for_thread(TID_2)
        self.assertEqual(root1.alloc_incl, 100)
        self.assertEqual(root2.alloc_incl, 200)

    def test_free_only_affects_correct_thread(self):
        TID_1 = 0xAAAA0001
        TID_2 = 0xBBBB0002
        r1 = _Rec(seq=10, ts=0.1, tid=TID_1, size=100, frames=_frames(PC_A, PC_ENTRY))
        r2 = _Rec(seq=20, ts=0.2, tid=TID_2, size=200, frames=_frames(PC_B, PC_ENTRY))
        # Free seq=10 (belongs to TID_1)
        free_events = [(0.3, 10, PC_A, 0)]
        ledger = CallChainLedger.build([r1, r2], free_events)

        root1 = ledger.root_for_thread(TID_1)
        root2 = ledger.root_for_thread(TID_2)
        self.assertEqual(root1.outstanding_incl, 0)    # freed
        self.assertEqual(root2.outstanding_incl, 200)  # untouched


class TestInclusiveRollup(unittest.TestCase):
    def test_deep_chain_inclusive(self):
        """A → B → C → D, each allocates 10 B. Root inclusive = 40 B."""
        r_A = _Rec(seq=1, ts=0.1, tid=TID_T, size=10, frames=_frames(PC_A, PC_ENTRY))
        r_B = _Rec(seq=2, ts=0.2, tid=TID_T, size=10, frames=_frames(PC_B, PC_A, PC_ENTRY))
        r_C = _Rec(seq=3, ts=0.3, tid=TID_T, size=10, frames=_frames(PC_C, PC_B, PC_A, PC_ENTRY))
        r_D = _Rec(seq=4, ts=0.4, tid=TID_T, size=10, frames=_frames(PC_D, PC_C, PC_B, PC_A, PC_ENTRY))
        ledger = CallChainLedger.build([r_A, r_B, r_C, r_D], [])
        root = ledger.root_for_thread(TID_T)
        self.assertEqual(root.alloc_incl, 40)
        self.assertEqual(root.alloc_cnt_incl, 4)

        entry_node = root.children[PC_ENTRY]
        self.assertEqual(entry_node.alloc_incl, 40)

        a_node = entry_node.children[PC_A]
        self.assertEqual(a_node.alloc_incl, 40)   # self(10) + B(10) + C(10) + D(10)
        self.assertEqual(a_node.alloc_self, 10)

    def test_partial_free_inclusive(self):
        """A allocates 10, B allocates 20. Free A's 10. Root outstanding = 20."""
        r_A = _Rec(seq=1, ts=0.1, tid=TID_T, size=10, frames=_frames(PC_A, PC_ENTRY))
        r_B = _Rec(seq=2, ts=0.2, tid=TID_T, size=20, frames=_frames(PC_B, PC_A, PC_ENTRY))
        free_events = [(0.3, 1, PC_A, 0)]
        ledger = CallChainLedger.build([r_A, r_B], free_events)
        root = ledger.root_for_thread(TID_T)
        self.assertEqual(root.alloc_incl, 30)
        self.assertEqual(root.freed_incl, 10)
        self.assertEqual(root.outstanding_incl, 20)


class TestBuildLedgerFromTrace(unittest.TestCase):
    def test_build_from_trace_data(self):
        r = _Rec(seq=1, ts=0.1, tid=TID_T, size=42, frames=_frames(PC_A, PC_ENTRY))
        td = _TraceData(
            free_events=[(0.2, 1, PC_A, 0)],
            shadow_ovf=[(0.5, 3, 128)],
        )
        ledger = build_ledger_from_trace([r], td)
        root = ledger.root_for_thread(TID_T)
        self.assertEqual(root.outstanding_incl, 0)   # freed
        self.assertTrue(ledger.has_free_attribution)
        self.assertEqual(ledger.shadow_overflow_count, 3)

    def test_build_from_none_trace_data(self):
        r = _Rec(seq=1, ts=0.1, tid=TID_T, size=10, frames=_frames(PC_A, PC_ENTRY))
        ledger = build_ledger_from_trace([r], None)
        self.assertFalse(ledger.has_free_attribution)


class TestExternalReleaserNode(unittest.TestCase):
    def test_unknown_free_site_creates_external_node(self):
        """A free-site PC not in any allocation chain → external releasers node."""
        r = _Rec(seq=1, ts=0.1, tid=TID_T, size=50, frames=_frames(PC_A, PC_ENTRY))
        PC_UNKNOWN = 0x40099999
        free_events = [(0.2, 1, PC_UNKNOWN, 0)]
        ledger = CallChainLedger.build([r], free_events)
        root = ledger.root_for_thread(TID_T)
        # Owner view: A's 50 B freed
        self.assertEqual(root.outstanding_incl, 0)
        # The external releaser node should exist
        ext_root = ledger._external_roots.get(TID_T)
        self.assertIsNotNone(ext_root)
        self.assertIn(PC_UNKNOWN, ext_root.children)
        ext_node = ext_root.children[PC_UNKNOWN]
        self.assertEqual(ext_node.released_self, 50)


if __name__ == '__main__':
    unittest.main(verbosity=2)