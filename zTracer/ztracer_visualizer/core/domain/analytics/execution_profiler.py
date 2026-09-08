# SPDX-License-Identifier: Apache-2.0

"""
@file execution_profiler.py
@brief CPU execution profiler — pure domain logic, no UI dependencies.

Analyzes periodic thread call-stack samples (perf_cs_thread events) to
identify hot functions using inclusive and exclusive counting.

Inclusive count:  A function is counted every time it appears at ANY depth
                  in a sample.  Identifies expensive application-level paths.

Exclusive count:  A function is counted only when it is the innermost frame
                  (depth == 0, the preemption point).  Pinpoints the exact
                  instruction where CPU time is spent.
"""

from __future__ import annotations

from collections import Counter
from typing import Dict, List, Optional, Tuple


class ExecutionProfiler:
    """
    Analyzes perf_cs_thread call-stack samples to produce hot-function rankings
    and per-thread call-stack timelines.

    Each event in callstack_events has the form:
        (ts: float, thread_idx: int, depth: int, pc_lo32: int)
    """

    def __init__(self, callstack_events: List[tuple]) -> None:
        self._events = callstack_events

    # ── Hot function analysis ─────────────────────────────────────────────────

    def hot_functions(
        self,
        thread_idx: Optional[int] = None,
        exclusive:  bool          = False,
        top_n:      int           = 20,
    ) -> List[Tuple[int, int]]:
        """
        Return [(pc_lo32, count)] sorted by frequency (descending).

        thread_idx=None  → aggregate across all threads.
        exclusive=False  → inclusive count (all frames).
        exclusive=True   → exclusive count (frame 0 only).
        """
        if thread_idx is None:
            if exclusive:
                pcs = [pc for _, _, depth, pc in self._events
                       if pc != 0 and depth == 0]
            else:
                pcs = [pc for _, _, depth, pc in self._events if pc != 0]
        else:
            if exclusive:
                pcs = [pc for _, tidx, depth, pc in self._events
                       if tidx == thread_idx and pc != 0 and depth == 0]
            else:
                pcs = [pc for _, tidx, depth, pc in self._events
                       if tidx == thread_idx and pc != 0]

        return Counter(pcs).most_common(top_n)

    # ── Per-thread call-stack timeline ────────────────────────────────────────

    def thread_callstack_samples(
        self,
        thread_idx: int,
    ) -> List[Tuple[float, List[int]]]:
        """
        Return [(ts, [pc0, pc1, ...])] — grouped call-stack samples for
        thread_idx.

        Consecutive frames within 10 ms of each other are grouped into a
        single sample.
        """
        evs = [
            (ts, depth, pc)
            for ts, tidx, depth, pc in self._events
            if tidx == thread_idx
        ]
        if not evs:
            return []

        samples: List[Tuple[float, List[int]]] = []
        current_ts:     Optional[float] = None
        current_frames: List[int]       = []

        for ts, depth, pc in sorted(evs, key=lambda x: (x[0], x[1])):
            if current_ts is None or abs(ts - current_ts) > 0.01:
                if current_frames:
                    samples.append((current_ts, current_frames[:]))
                current_ts     = ts
                current_frames = [0] * 8
            if depth < len(current_frames):
                current_frames[depth] = pc

        if current_frames:
            samples.append((current_ts, current_frames[:]))

        return samples

    # ── Thread index enumeration ──────────────────────────────────────────────

    def active_thread_indices(self) -> List[int]:
        """Return sorted list of thread indices that have call-stack data."""
        return sorted({tidx for _, tidx, _, _ in self._events})

    # ── CPU time distribution ─────────────────────────────────────────────────

    def cpu_time_by_thread(self) -> Dict[int, int]:
        """
        Return {thread_idx → exclusive_sample_count} — a proxy for CPU time
        distribution across threads.
        """
        return dict(Counter(
            tidx for _, tidx, depth, pc in self._events
            if depth == 0 and pc != 0
        ))