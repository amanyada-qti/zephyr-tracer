# SPDX-License-Identifier: Apache-2.0

"""
@file heap_replayer.py
@brief Per-thread heap allocation shadow tracker — pure domain logic.

Replays chronological perf_heap_tid_alloc / perf_heap_tid_free events to:
  - Track current outstanding allocated bytes per thread.
  - Compute peak (high-watermark) outstanding bytes per thread.
  - Identify leaked allocations (alloc without matching free).

No PySide6 or UI framework dependencies exist in this module.
"""

from __future__ import annotations

from typing import Dict, List, Optional, Tuple

from ..models.symbols import AllocRecord


class HeapReplayer:
    """
    Processes chronological allocation events to track per-thread heap usage
    and identify memory leaks.

    Usage:
        replayer = HeapReplayer()
        for ts, tid, size in alloc_events:
            replayer.process_allocation(tid, size, ts=ts)
        for ts, tid, size in free_events:
            replayer.process_free(tid, size)
        leaks = replayer.get_leaked_records()
    """

    def __init__(self) -> None:
        # {tid_lo32 → current outstanding bytes}
        self._current:  Dict[int, int] = {}
        # {tid_lo32 → peak outstanding bytes}
        self._peak:     Dict[int, int] = {}
        # {ptr_lo32 → AllocRecord} — active (not yet freed) allocations
        self._active:   Dict[int, AllocRecord] = {}
        # Monotonically increasing sequence counter for records without seq_id
        self._seq_auto: int = 0

    # ── Allocation processing ─────────────────────────────────────────────────

    def process_allocation(
        self,
        tid:      int,
        size:     int,
        ptr:      int   = 0,
        ts:       float = 0.0,
        seq_id:   int   = -1,
        tid_name: str   = '',
        frames:   Optional[List[int]] = None,
    ) -> None:
        """Record a new heap allocation."""
        self._current[tid] = self._current.get(tid, 0) + size
        self._peak[tid]    = max(self._peak.get(tid, 0), self._current[tid])

        if ptr:
            if seq_id < 0:
                seq_id = self._seq_auto
                self._seq_auto += 1
            self._active[ptr] = AllocRecord(
                seq_id=seq_id,
                timestamp=ts,
                tid=tid,
                tid_name=tid_name,
                pointer_addr=ptr,
                allocated_bytes=size,
                frames=frames or [],
                is_leaked=True,   # assumed leaked until freed
            )

    def process_free(
        self,
        tid:  int,
        size: int,
        ptr:  int = 0,
    ) -> None:
        """Record a heap free operation."""
        if size > 0:
            self._current[tid] = max(0, self._current.get(tid, 0) - size)
        if ptr and ptr in self._active:
            del self._active[ptr]

    # ── Query interface ───────────────────────────────────────────────────────

    def get_peak_by_tid(self) -> Dict[int, int]:
        """Return {tid_lo32 → peak_outstanding_bytes}."""
        return dict(self._peak)

    def get_current_by_tid(self) -> Dict[int, int]:
        """Return {tid_lo32 → current_outstanding_bytes}."""
        return dict(self._current)

    def get_leaked_records(self) -> List[AllocRecord]:
        """Return all active (not yet freed) AllocRecord objects."""
        return list(self._active.values())

    def total_leaked_bytes(self) -> int:
        """Return total bytes in active (leaked) allocations."""
        return sum(r.allocated_bytes for r in self._active.values())

    # ── Timeline replay ───────────────────────────────────────────────────────

    @staticmethod
    def build_timeline(
        alloc_events: List[tuple],
        tid:          int,
    ) -> List[Tuple[float, int]]:
        """
        Replay perf_heap_tid_alloc events for a single thread to produce a
        cumulative allocation timeline: [(ts, cumulative_bytes), ...].

        Used by the Memory Dashboard Q2 chart.
        """
        evs = sorted(
            [(ts, size) for ts, t, size in alloc_events if t == tid],
            key=lambda x: x[0],
        )
        running = 0
        pts: List[Tuple[float, int]] = []
        for ts, size in evs:
            running += size
            pts.append((ts, running))
        return pts