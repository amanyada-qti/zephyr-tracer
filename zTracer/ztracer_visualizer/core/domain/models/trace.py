# SPDX-License-Identifier: Apache-2.0

"""
@file trace.py
@brief Core domain models for trace data.

Defines Segment and TraceData — the primary domain entities produced by the
parsing pipeline and consumed by the presentation layer.

Design principles:
  - Segment uses __slots__ to minimize per-object memory overhead.
  - TraceData maintains pre-sorted segment arrays and indexed event maps
    to enable O(log N) binary-search viewport queries instead of O(N) scans.
  - No PySide6 or UI framework dependencies exist in this module.
"""

from __future__ import annotations

import bisect
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Tuple


# ── Thread color utility (canonical, shared by parser and presentation) ───────

def _hsl_to_hex(h: float, s: float, l: float) -> str:
    """Convert HSL values in degrees/percent to #RRGGBB."""
    h = (h % 360.0) / 360.0
    s = max(0.0, min(100.0, s)) / 100.0
    l = max(0.0, min(100.0, l)) / 100.0

    def _hue_to_rgb(p: float, q: float, t: float) -> float:
        if t < 0.0: t += 1.0
        if t > 1.0: t -= 1.0
        if t < 1.0 / 6.0: return p + (q - p) * 6.0 * t
        if t < 1.0 / 2.0: return q
        if t < 2.0 / 3.0: return p + (q - p) * (2.0 / 3.0 - t) * 6.0
        return p

    if s == 0.0:
        r = g = b = l
    else:
        q = l * (1.0 + s) if l < 0.5 else l + s - l * s
        p = 2.0 * l - q
        r = _hue_to_rgb(p, q, h + 1.0 / 3.0)
        g = _hue_to_rgb(p, q, h)
        b = _hue_to_rgb(p, q, h - 1.0 / 3.0)

    return f'#{int(r * 255):02x}{int(g * 255):02x}{int(b * 255):02x}'


def thread_color(thread_idx: int) -> str:
    """
    Stable deterministic per-thread pastel color.

    Uses golden-angle hue spacing so at least 50 thread IDs receive visually
    distinct colors without repeating.  Saturation and lightness are kept in a
    muted range so colors are visually distinct but not eye-straining on a dark
    background.

    This is the canonical implementation — both the domain parser layer
    (strategies.py) and the presentation layer (dark_theme.py) import from
    here to guarantee that CPU lane blocks and thread legend swatches always
    resolve to the exact same color for any given thread index.
    """
    golden_angle = 137.508
    hue = (float(thread_idx) * golden_angle) % 360.0
    saturation = 38.0 + float((thread_idx * 13) % 14)   # 38..51%
    lightness  = 65.0 + float((thread_idx * 9)  % 10)   # 65..74%
    return _hsl_to_hex(hue, saturation, lightness)


# ── Segment ───────────────────────────────────────────────────────────────────

class Segment:
    """
    A single thread execution block on a CPU core.

    Uses __slots__ to minimize per-object memory overhead when millions of
    segments are held in memory simultaneously.
    """
    __slots__ = (
        'start_time', 'end_time', 'core_id',
        'thread_idx', 'priority', 'label', 'color', 'is_cpu_row',
    )

    def __init__(
        self,
        start_time: float,
        end_time:   float,
        core_id:    int,
        thread_idx: int,
        priority:   int,
        label:      str,
        color:      str,
        is_cpu_row: bool,
    ) -> None:
        self.start_time = start_time
        self.end_time   = end_time
        self.core_id    = core_id
        self.thread_idx = thread_idx
        self.priority   = priority
        self.label      = label
        self.color      = color
        self.is_cpu_row = is_cpu_row

    @property
    def duration(self) -> float:
        return self.end_time - self.start_time

    def contains(self, t: float) -> bool:
        return self.start_time <= t <= self.end_time

    def __repr__(self) -> str:
        return (
            f'Segment(label={self.label!r}, cpu={self.core_id}, '
            f't=[{self.start_time:.6f}, {self.end_time:.6f}])'
        )


# ── TraceData ─────────────────────────────────────────────────────────────────

@dataclass
class TraceData:
    """
    Complete parsed trace dataset.

    Segments are stored sorted by start_time to enable O(log N) viewport
    queries via binary search.  All event lists are indexed by type for
    fast per-category access.
    """
    path:            str                    = ''
    events:          Dict[str, List[tuple]] = field(default_factory=dict)
    segments:        List[Segment]          = field(default_factory=list)
    cpu_segments:    Dict[int, List[tuple]] = field(default_factory=dict)
    thread_segments: Dict[int, List[tuple]] = field(default_factory=dict)
    total_duration:  float                  = 0.0
    thread_name_map: Dict[int, str]         = field(default_factory=dict)
    n_cpus:          int                    = 2   # detected from trace by _detect_n_cpus()

    # ── Viewport query ────────────────────────────────────────────────────────

    def query_segments_in_range(self, t_start: float, t_end: float) -> List[Segment]:
        """
        Return all segments that overlap [t_start, t_end].

        Uses binary search on the sorted segment list — O(log N + K) where K
        is the number of visible segments.  Never scans the full list.
        """
        if not self.segments:
            return []
        # Find first segment whose end_time > t_start
        lo = bisect.bisect_left(
            self.segments, t_start,
            key=lambda s: s.end_time,
        )
        # Find last segment whose start_time < t_end
        hi = bisect.bisect_right(
            self.segments, t_end,
            key=lambda s: s.start_time,
        )
        return self.segments[lo:hi]

    def segment_at(self, t: float, core_id: int) -> Optional[Segment]:
        """Return the segment running on core_id at time t, or None."""
        for seg in self.query_segments_in_range(t, t):
            if seg.is_cpu_row and seg.core_id == core_id:
                return seg
        return None

    # ── Event accessors ───────────────────────────────────────────────────────

    def get_events(self, name: str) -> List[tuple]:
        return self.events.get(name, [])

    @property
    def thread_cpu_events(self) -> List[tuple]:
        return self.events.get('perf_thread_cpu', [])

    @property
    def migration_events(self) -> List[tuple]:
        return self.events.get('perf_migration', [])

    @property
    def cpu_load_events(self) -> List[tuple]:
        return self.events.get('perf_cpu_load', [])

    @property
    def heap_alloc_events(self) -> List[tuple]:
        return self.events.get('perf_heap_alloc', [])

    @property
    def heap_free_events(self) -> List[tuple]:
        return self.events.get('perf_heap_free', [])

    @property
    def heap_max_events(self) -> List[tuple]:
        return self.events.get('perf_heap_max', [])

    @property
    def thread_heap_alloc_events(self) -> List[tuple]:
        return self.events.get('perf_heap_tid_alloc', [])

    @property
    def thread_heap_free_events(self) -> List[tuple]:
        return self.events.get('perf_heap_tid_free', [])

    @property
    def thread_heap_peak(self) -> dict:
        return self.events.get('_thread_heap_peak', {})

    @property
    def alloc_callstacks(self) -> dict:
        return self.events.get('_alloc_callstacks', {})

    @property
    def seq_to_ptr(self) -> dict:
        return self.events.get('_seq_to_ptr', {})

    @property
    def seq_to_size(self) -> dict:
        """seq → size mapping emitted by perf_heap_alloc_sz (Blocker 3 fix).

        Returns an empty dict for traces captured before the fix was applied,
        allowing heap_profiler._build_records() to fall back to the legacy
        timestamp-window zip automatically.
        """
        return self.events.get('_seq_to_size', {})

    @property
    def seq_to_tid(self) -> dict:
        """seq → tid mapping emitted by perf_heap_alloc_tid (Fix 1 — SMP race fix).

        Binds each allocation sequence number to the TID of the allocating thread
        in the probe's own argument fields, eliminating the positional-zip race
        that caused ~1.9% of allocations to be attributed to the wrong thread on
        a 2-CPU system.

        Returns an empty dict for traces captured before the fix was applied,
        allowing heap_profiler._build_records() to fall back to the legacy
        timestamp-window zip automatically.
        """
        return self.events.get('_seq_to_tid', {})

    @property
    def thread_callstack_events(self) -> List[tuple]:
        return self.events.get('perf_cs_thread', [])

    @property
    def thread_util_events(self) -> List[tuple]:
        return self.events.get('perf_thread_util', [])

    @property
    def thread_prio_events(self) -> List[tuple]:
        return self.events.get('perf_thread_prio', [])

    @property
    def thread_stack_events(self) -> List[tuple]:
        return self.events.get('perf_thread_stack', [])

    @property
    def thread_stack_alloc_events(self) -> List[tuple]:
        return (
            self.events.get('perf_stack_alloc', [])
            or self.events.get('perf_thread_stack_alloc', [])
            or self.events.get('perf_thread_stack_a', [])
        )

    @property
    def cpu_exec_events(self) -> List[tuple]:
        return self.events.get('perf_cpu_exec', [])

    @property
    def cpu_total_events(self) -> List[tuple]:
        return self.events.get('perf_cpu_total', [])

    @property
    def cpu_inst_events(self) -> List[tuple]:
        return self.events.get('perf_cpu_inst', [])

    @property
    def sys_util_events(self) -> List[tuple]:
        return self.events.get('perf_sys_util', [])

    @property
    def slab_used_events(self) -> List[tuple]:
        return self.events.get('perf_slab_used', [])

    @property
    def slab_free_events(self) -> List[tuple]:
        return self.events.get('perf_slab_free', [])

    @property
    def slab_max_events(self) -> List[tuple]:
        return self.events.get('perf_slab_max', [])

    @property
    def ram_used_events(self) -> List[tuple]:
        return self.events.get('perf_ram_used', [])

    @property
    def phys_ram_events(self) -> List[tuple]:
        return self.events.get('perf_phys_ram', [])

    @property
    def mmu_status_events(self) -> List[tuple]:
        return self.events.get('perf_mmu_status', [])

    @property
    def guard_band_events(self) -> List[tuple]:
        # Accept both old name (perf_guard_band_size, 20 chars — caused CTF desync)
        # and new safe name (perf_guard_band, 15 chars).
        return (self.events.get('perf_guard_band', [])
                or self.events.get('perf_guard_band_size', []))

    @property
    def vas_pas_events(self) -> List[tuple]:
        return self.events.get('perf_vas_pas', [])

    @property
    def page_fault_events(self) -> List[tuple]:
        return self.events.get('perf_page_faults', [])

    @property
    def page_frame_events(self) -> List[tuple]:
        return self.events.get('perf_page_frames', [])

    @property
    def rom_image_events(self) -> List[tuple]:
        return self.events.get('perf_rom_image', [])

    @property
    def heap_pool_events(self) -> List[tuple]:
        """Configured heap pool size from perf_heap_pool events.

        Each entry: (ts: float, pool_size: int, 0)
          pool_size = CONFIG_HEAP_MEM_POOL_SIZE in bytes.

        Empty list for traces captured before the Tier-2 firmware.
        Falls back to None via heap_pool_size property.
        """
        return self.events.get('perf_heap_pool', [])

    @property
    def heap_pool_size(self) -> Optional[int]:
        """Return the configured heap pool size in bytes, or None.

        Uses the most recent perf_heap_pool event (arg0 = pool_size).
        Returns None for old traces that don't emit this event.
        """
        ev = self.heap_pool_events
        return ev[-1][1] if ev else None   # (ts, arg0=pool_size, arg1=0)

    @property
    def slab_info_events(self) -> List[tuple]:
        """Per-slab block_size and num_blocks from perf_slab_info events.

        Each entry: (ts: float, arg0: int, arg1: int)
          arg0 = (slab_idx << 16) | (block_size & 0xFFFF)
          arg1 = num_blocks (total capacity)

        Empty list for traces captured before the Tier-2 firmware.
        """
        return self.events.get('perf_slab_info', [])

    def slab_block_size(self, slab_idx: int) -> int:
        """Return the block size in bytes for slab_idx.

        block_size is not accessible through the Zephyr v4.3.0 public API.
        Always returns 64 (the default slab block size used by the probe).
        """
        return 64   # Zephyr v4.3.0 public API does not expose block_size

    def slab_num_blocks(self, slab_idx: int) -> Optional[int]:
        """Return the total block capacity for slab_idx, or None.

        perf_slab_info format: arg0 = slab_idx, arg1 = num_blocks (total).
        """
        for _ts, arg0, arg1 in reversed(self.slab_info_events):
            if arg0 == slab_idx:   # arg0 is now just slab_idx (not packed)
                return arg1
        return None

    # ── Derived metrics ───────────────────────────────────────────────────────

    _CYCLES_SCALE = 1000

    def cpu_avg_load(self, cpu_id: int) -> Optional[float]:
        loads = [ld for ts, cid, ld in self.cpu_load_events if cid == cpu_id]
        return sum(loads) / len(loads) if loads else None

    def thread_latest_util(self, thread_idx: int) -> Optional[float]:
        vals = [u for ts, tidx, u in self.thread_util_events if tidx == thread_idx]
        return vals[-1] if vals else None

    def thread_latest_prio(self, thread_idx: int) -> Optional[int]:
        vals = [p for ts, tidx, p in self.thread_prio_events if tidx == thread_idx]
        return vals[-1] if vals else None

    def thread_migration_count(self, thread_idx: int) -> int:
        return sum(1 for ts, cpu_id, tidx in self.migration_events
                   if tidx == thread_idx)

    def thread_migration_count_at_ts(self, thread_idx: int, ts: float) -> int:
        return sum(1 for t, cpu_id, tidx in self.migration_events
                   if tidx == thread_idx and t <= ts + 0.001)

    def thread_latest_stack(self, thread_idx: int) -> Optional[int]:
        vals = [s for ts, tidx, s in self.thread_stack_events if tidx == thread_idx]
        return vals[-1] if vals else None

    def thread_latest_stack_alloc(self, thread_idx: int) -> Optional[int]:
        vals = [s for ts, tidx, s in self.thread_stack_alloc_events if tidx == thread_idx]
        return vals[-1] if vals else None

    def thread_stack_at_ts(self, thread_idx: int, ts: float) -> Optional[int]:
        vals = [(t, s) for t, tidx, s in self.thread_stack_events
                if tidx == thread_idx and t <= ts + 0.001]
        return vals[-1][1] if vals else None

    def heap_alloc_at_ts(self, ts: float) -> Optional[int]:
        vals = [(t, b) for t, _, b in self.heap_alloc_events if t <= ts + 0.001]
        return vals[-1][1] if vals else None

    def cpu_exec_delta(self, cpu_id: int) -> Optional[int]:
        vals = [e[2] for e in self.cpu_exec_events if e[1] == cpu_id]
        if not vals:
            return None
        delta = vals[-1] - vals[0]
        if delta < 0:
            delta += (1 << 32)
        return delta * self._CYCLES_SCALE or None

    def cpu_total_delta(self, cpu_id: int) -> Optional[int]:
        vals = [e[2] for e in self.cpu_total_events if e[1] == cpu_id]
        if not vals:
            return None
        delta = vals[-1] - vals[0]
        if delta < 0:
            delta += (1 << 32)
        return delta * self._CYCLES_SCALE or None

    def total_parsed_events(self) -> int:
        return sum(
            len(v) for k, v in self.events.items()
            if not k.startswith('_') and isinstance(v, list)
        )

    @property
    def free_site_events(self) -> List[tuple]:
        """Free-site attribution events from perf_heap_free_ev.

        Each entry: (ts: float, seq: int, free_site_pc: int, flags: int)
          seq          = alloc sequence number of the freed block
          free_site_pc = PC of the direct caller of k_free
          flags        = 0 (k_free) or 1 (k_realloc old-block release)

        Empty list for traces captured before the Call-Chain Ledger firmware.
        """
        return self.events.get('_free_events', [])

    @property
    def shadow_overflow_events(self) -> List[tuple]:
        """Shadow table overflow diagnostic events (perf_heap_shadow_ovf).

        Each entry: (ts: float, overflow_count: int, shadow_size: int)
        Empty list when no overflow occurred.
        """
        return self.events.get('perf_heap_shadow_ovf', [])

    def has_free_attribution(self) -> bool:
        """Return True if this trace contains free-site attribution data.

        Used by the Call-Chain Memory Ledger tab to decide whether to show
        the full owner+releaser view or the owner-only degraded view.
        """
        return bool(self.free_site_events)

    def has_callstack_data(self) -> bool:
        return bool(self.alloc_callstacks)

    def has_thread_callstack_data(self) -> bool:
        return bool(self.thread_callstack_events)

    def _build_tid_to_idx(self) -> Dict[int, int]:
        return {
            (int(tid) & 0xFFFFFFFF): int(idx)
            for ts, idx, tid in self.events.get('perf_tid_map', [])
        }

    def thread_heap_peak_by_idx(self, thread_idx: int) -> Optional[int]:
        idx_to_tid = {v: k for k, v in self._build_tid_to_idx().items()}
        tid = idx_to_tid.get(thread_idx)
        return self.thread_heap_peak.get(tid) if tid is not None else None

    # ── Physical RAM helpers ──────────────────────────────────────────────────

    @property
    def phys_ram_used(self) -> Optional[int]:
        ev = self.phys_ram_events
        return ev[-1][1] if ev else None

    @property
    def phys_ram_free(self) -> Optional[int]:
        ev = self.phys_ram_events
        return ev[-1][2] if ev else None

    @property
    def phys_ram_total(self) -> Optional[int]:
        used = self.phys_ram_used
        free = self.phys_ram_free
        if used is not None and free is not None:
            return used + free
        return None

    @property
    def mmu_enabled(self) -> bool:
        ev = self.mmu_status_events
        return bool(ev[-1][1]) if ev else False

    @property
    def mmu_page_size(self) -> int:
        ev = self.mmu_status_events
        return ev[-1][2] if ev else 4096

    @property
    def hw_stack_protection(self) -> bool:
        ev = self.guard_band_events
        return bool(ev[-1][1]) if ev else False

    @property
    def guard_band_total(self) -> int:
        ev = self.guard_band_events
        if ev and ev[-1][1] > 0:
            return ev[-1][1] * ev[-1][2]
        return 0

    @property
    def page_evict_events(self) -> List[tuple]:
        return self.events.get('perf_page_evict', [])

    @property
    def vas_size(self) -> Optional[int]:
        ev = self.vas_pas_events
        return ev[-1][1] if ev else None

    @property
    def pas_size(self) -> Optional[int]:
        ev = self.vas_pas_events
        return ev[-1][2] if ev else None

    @property
    def demand_paging_enabled(self) -> bool:
        ev = self.page_fault_events
        return bool(ev and any(e[1] > 0 or e[2] > 0 for e in ev))

    @property
    def total_page_faults(self) -> int:
        ev = self.page_fault_events
        return ev[-1][1] if ev else 0

    @property
    def free_page_frames(self) -> int:
        ev = self.page_frame_events
        return ev[-1][1] if ev else 0

    @property
    def total_page_frames(self) -> int:
        ev = self.page_frame_events
        return ev[-1][2] if ev else 0

    # ── ROM / Flash helpers ───────────────────────────────────────────────────

    @property
    def rom_phys_events(self) -> List[tuple]:
        return self.events.get('perf_rom_phys', [])

    @property
    def rom_used_events(self) -> List[tuple]:
        return self.events.get('perf_rom_used', [])

    @property
    def rom_binary_size(self) -> Optional[int]:
        ev = self.rom_image_events
        if ev:
            return ev[-1][1]
        ev = self.rom_used_events
        if ev:
            return ev[-1][1]
        return None

    @property
    def rom_total(self) -> Optional[int]:
        for ev_list in (self.rom_image_events, self.rom_phys_events,
                        self.rom_used_events):
            if ev_list:
                return ev_list[-1][2]
        return None

    @property
    def rom_free(self) -> Optional[int]:
        total = self.rom_total
        used  = self.rom_binary_size
        if total is not None and used is not None:
            return max(0, total - used)
        return None

    @property
    def is_xip_build(self) -> bool:
        return bool(self.rom_used_events)

    # ── Thread call-stack profiling delegators ────────────────────────────────
    # The execution profiling algorithms live in ExecutionProfiler
    # (domain/analytics/execution_profiler.py) to keep TraceData a clean data
    # holder.  These lightweight delegators expose the same interface that the
    # legacy data_model.TraceData provided so that presentation widgets can
    # query hot functions and call-stack samples directly from the TraceData
    # object without importing or instantiating ExecutionProfiler themselves.

    def hot_functions(
        self,
        thread_idx: Optional[int] = None,
        exclusive:  bool          = False,
        top_n:      int           = 20,
    ) -> List[Tuple[int, int]]:
        """Return [(pc_lo32, count)] sorted by frequency — hot function analysis.

        Delegates to ExecutionProfiler.hot_functions().

        exclusive=False (default): INCLUSIVE count — all frames in call stack.
          Counts a function every time it appears at ANY depth in a sample.
          Shows which functions are "on the stack" most often.
          USE THIS to find application-level functions.

        exclusive=True: EXCLUSIVE count — Frame 0 only (preemption point).
          Counts a function only when it is the innermost executing function.
          USE THIS to find the exact instruction where CPU time is spent.

        If thread_idx is None, aggregate across all threads.
        """
        from core.domain.analytics.execution_profiler import ExecutionProfiler
        return ExecutionProfiler(self.thread_callstack_events).hot_functions(
            thread_idx, exclusive, top_n)

    def thread_callstack_samples(
        self,
        thread_idx: int,
    ) -> List[Tuple[float, List[int]]]:
        """Return [(ts, [pc0, pc1, ...])] — grouped call-stack samples for thread_idx.

        Consecutive frames within 10 ms of each other are grouped into a
        single sample.  Delegates to ExecutionProfiler.thread_callstack_samples().
        """
        from core.domain.analytics.execution_profiler import ExecutionProfiler
        return ExecutionProfiler(self.thread_callstack_events).thread_callstack_samples(
            thread_idx)
