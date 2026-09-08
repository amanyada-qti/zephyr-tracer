# SPDX-License-Identifier: Apache-2.0

"""
@file test_analytics.py
@brief Unit tests for domain analytics: HeapReplayer and ExecutionProfiler.
"""

import sys
import os
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', '..', '..'))

from core.domain.analytics.heap_replayer import HeapReplayer
from core.domain.analytics.execution_profiler import ExecutionProfiler


class TestHeapReplayer(unittest.TestCase):

    def test_allocation_increases_current(self):
        r = HeapReplayer()
        r.process_allocation(tid=1, size=512, ts=0.1)
        self.assertEqual(r.get_current_by_tid()[1], 512)

    def test_free_decreases_current(self):
        r = HeapReplayer()
        r.process_allocation(tid=1, size=512, ts=0.1)
        r.process_free(tid=1, size=256)
        self.assertEqual(r.get_current_by_tid()[1], 256)

    def test_free_does_not_go_negative(self):
        r = HeapReplayer()
        r.process_allocation(tid=1, size=100, ts=0.1)
        r.process_free(tid=1, size=200)
        self.assertEqual(r.get_current_by_tid()[1], 0)

    def test_peak_tracks_maximum(self):
        r = HeapReplayer()
        r.process_allocation(tid=1, size=512, ts=0.1)
        r.process_allocation(tid=1, size=256, ts=0.2)
        r.process_free(tid=1, size=512)
        peak = r.get_peak_by_tid()
        self.assertEqual(peak[1], 768)  # 512 + 256

    def test_leaked_records_identified(self):
        r = HeapReplayer()
        r.process_allocation(tid=1, size=128, ptr=0xDEAD, ts=0.1)
        r.process_allocation(tid=1, size=64,  ptr=0xBEEF, ts=0.2)
        r.process_free(tid=1, size=128, ptr=0xDEAD)
        leaks = r.get_leaked_records()
        self.assertEqual(len(leaks), 1)
        self.assertEqual(leaks[0].pointer_addr, 0xBEEF)

    def test_total_leaked_bytes(self):
        r = HeapReplayer()
        r.process_allocation(tid=1, size=100, ptr=0x1000, ts=0.1)
        r.process_allocation(tid=1, size=200, ptr=0x2000, ts=0.2)
        self.assertEqual(r.total_leaked_bytes(), 300)

    def test_build_timeline_static_method(self):
        alloc_events = [
            (0.1, 1, 100),
            (0.2, 1, 200),
            (0.3, 2, 50),   # different tid — should be excluded
        ]
        pts = HeapReplayer.build_timeline(alloc_events, tid=1)
        self.assertEqual(len(pts), 2)
        self.assertEqual(pts[0][1], 100)
        self.assertEqual(pts[1][1], 300)  # cumulative

    def test_multiple_threads_independent(self):
        r = HeapReplayer()
        r.process_allocation(tid=1, size=100, ts=0.1)
        r.process_allocation(tid=2, size=200, ts=0.2)
        current = r.get_current_by_tid()
        self.assertEqual(current[1], 100)
        self.assertEqual(current[2], 200)


class TestExecutionProfiler(unittest.TestCase):

    def _make_events(self):
        # (ts, thread_idx, depth, pc)
        return [
            (0.0, 0, 0, 0x1000),
            (0.0, 0, 1, 0x2000),
            (0.1, 0, 0, 0x1000),
            (0.1, 1, 0, 0x3000),
            (0.2, 0, 0, 0x1000),
        ]

    def test_inclusive_counts_all_frames(self):
        profiler = ExecutionProfiler(self._make_events())
        hot = dict(profiler.hot_functions(exclusive=False))
        # 0x1000 appears at depth 0 three times
        self.assertIn(0x1000, hot)
        self.assertEqual(hot[0x1000], 3)
        # 0x2000 appears at depth 1 once
        self.assertIn(0x2000, hot)
        self.assertEqual(hot[0x2000], 1)

    def test_exclusive_counts_only_frame0(self):
        profiler = ExecutionProfiler(self._make_events())
        hot = dict(profiler.hot_functions(exclusive=True))
        # 0x2000 is at depth 1 — should NOT appear in exclusive
        self.assertNotIn(0x2000, hot)
        # 0x1000 at depth 0 appears 3 times
        self.assertEqual(hot.get(0x1000, 0), 3)

    def test_per_thread_filter(self):
        profiler = ExecutionProfiler(self._make_events())
        hot = dict(profiler.hot_functions(thread_idx=1, exclusive=False))
        # Thread 1 only has 0x3000
        self.assertIn(0x3000, hot)
        self.assertNotIn(0x1000, hot)

    def test_active_thread_indices(self):
        profiler = ExecutionProfiler(self._make_events())
        indices = profiler.active_thread_indices()
        self.assertIn(0, indices)
        self.assertIn(1, indices)

    def test_cpu_time_by_thread(self):
        profiler = ExecutionProfiler(self._make_events())
        dist = profiler.cpu_time_by_thread()
        # Thread 0 has 3 exclusive samples, thread 1 has 1
        self.assertEqual(dist[0], 3)
        self.assertEqual(dist[1], 1)

    def test_empty_events_returns_empty(self):
        profiler = ExecutionProfiler([])
        self.assertEqual(profiler.hot_functions(), [])
        self.assertEqual(profiler.active_thread_indices(), [])

    def test_thread_callstack_samples_grouped(self):
        events = [
            (0.0, 0, 0, 0x1000),
            (0.0, 0, 1, 0x2000),
            (1.0, 0, 0, 0x3000),  # > 10ms gap — new sample
        ]
        profiler = ExecutionProfiler(events)
        samples = profiler.thread_callstack_samples(thread_idx=0)
        self.assertEqual(len(samples), 2)
        self.assertEqual(samples[0][1][0], 0x1000)
        self.assertEqual(samples[0][1][1], 0x2000)


if __name__ == '__main__':
    unittest.main()