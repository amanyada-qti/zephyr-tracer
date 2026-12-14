# SPDX-License-Identifier: Apache-2.0

"""
@file test_parsers.py
@brief Unit tests for the domain parsing layer.

Tests cover:
  - Timestamp normalization
  - Native context-switch event extraction
  - Custom named event extraction
  - Thread name chunk reconstruction
  - All six segment-building strategies
  - Binary-search viewport query correctness
"""

import sys
import os
import unittest
import tempfile

# Add project root to path for imports
sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', '..', '..'))

from core.domain.parsers.line_tokenizer import tokenize_trace_file, _ts_to_seconds
from core.domain.parsers.strategies import build_trace_data, _build_native_segments
from core.domain.models.trace import Segment, TraceData


# ── Helpers ───────────────────────────────────────────────────────────────────

def _write_trace(lines: list) -> str:
    """Write trace lines to a temp file and return its path."""
    f = tempfile.NamedTemporaryFile(
        mode='w', suffix='.txt', delete=False, encoding='utf-8')
    f.write('\n'.join(lines))
    f.close()
    return f.name


# ── Timestamp tests ───────────────────────────────────────────────────────────

class TestTimestampParsing(unittest.TestCase):

    def test_basic_seconds(self):
        self.assertAlmostEqual(_ts_to_seconds('00:00:01.000000000'), 1.0)

    def test_minutes(self):
        self.assertAlmostEqual(_ts_to_seconds('00:01:00.000000000'), 60.0)

    def test_hours(self):
        self.assertAlmostEqual(_ts_to_seconds('01:00:00.000000000'), 3600.0)

    def test_fractional(self):
        result = _ts_to_seconds('00:00:00.500000000')
        self.assertAlmostEqual(result, 0.5, places=6)

    def test_invalid_returns_zero(self):
        self.assertEqual(_ts_to_seconds('invalid'), 0.0)


# ── Tokenizer tests ───────────────────────────────────────────────────────────

class TestLineTokenizer(unittest.TestCase):

    def _make_trace(self, lines):
        path = _write_trace(lines)
        try:
            return tokenize_trace_file(path)
        finally:
            os.unlink(path)

    def test_context_switch_in_extracted(self):
        lines = [
            '[00:00:00.100000000] zephyr:thread_switched_in: { cpu_id = 0, thread_id = 0x1000, name = "main" }',
        ]
        events = self._make_trace(lines)
        self.assertIn('thread_switched_in', events)
        self.assertEqual(len(events['thread_switched_in']), 1)
        ts, tid, cpu = events['thread_switched_in'][0]
        self.assertAlmostEqual(ts, 0.0, places=6)
        self.assertEqual(cpu, 0)

    def test_context_switch_out_extracted(self):
        lines = [
            '[00:00:00.100000000] zephyr:thread_switched_in: { cpu_id = 0, thread_id = 0x1000, name = "main" }',
            '[00:00:00.200000000] zephyr:thread_switched_out: { cpu_id = 0, thread_id = 0x1000, name = "main" }',
        ]
        events = self._make_trace(lines)
        self.assertIn('thread_switched_out', events)
        ts, tid, cpu = events['thread_switched_out'][0]
        self.assertAlmostEqual(ts, 0.1, places=6)

    def test_named_event_extracted(self):
        lines = [
            '[00:00:00.100000000] zephyr:named_event: { name = "perf_cpu_load", arg0 = 0, arg1 = 75 }',
        ]
        events = self._make_trace(lines)
        self.assertIn('perf_cpu_load', events)
        ts, a0, a1 = events['perf_cpu_load'][0]
        self.assertEqual(a0, 0)
        self.assertEqual(a1, 75)

    def test_thread_name_chunk_reconstruction(self):
        # Pack 'main' into 4-byte chunk: m=0x6d, a=0x61, i=0x69, n=0x6e
        packed = ord('m') | (ord('a') << 8) | (ord('i') << 16) | (ord('n') << 24)
        lines = [
            f'[00:00:00.100000000] zephyr:named_event: {{ name = "perf_tid_map", arg0 = 0, arg1 = 0x1000 }}',
            f'[00:00:00.101000000] zephyr:named_event: {{ name = "perf_tname0", arg0 = 0, arg1 = {packed} }}',
        ]
        events = self._make_trace(lines)
        names = events.get('_thread_names', {})
        self.assertIn(0, names)
        self.assertEqual(names[0], 'main')

    def test_isr_events_extracted(self):
        lines = [
            '[00:00:00.100000000] zephyr:isr_enter: { cpu_id = 1 }',
            '[00:00:00.110000000] zephyr:isr_exit: { cpu_id = 1 }',
        ]
        events = self._make_trace(lines)
        self.assertIn('isr_enter', events)
        self.assertIn('isr_exit', events)
        self.assertEqual(events['isr_enter'][0][1], 1)

    def test_heap_tid_alloc_tracking(self):
        lines = [
            '[00:00:00.100000000] zephyr:named_event: { name = "perf_heap_tid_alloc", arg0 = 0x1000, arg1 = 512 }',
            '[00:00:00.200000000] zephyr:named_event: { name = "perf_heap_tid_alloc", arg0 = 0x1000, arg1 = 256 }',
        ]
        events = self._make_trace(lines)
        peak = events.get('_thread_heap_peak', {})
        self.assertIn(0x1000, peak)
        self.assertEqual(peak[0x1000], 768)  # 512 + 256

    def test_empty_file_returns_empty_events(self):
        events = self._make_trace([])
        self.assertIsInstance(events, dict)


# ── Strategy tests ────────────────────────────────────────────────────────────

class TestSegmentStrategies(unittest.TestCase):

    def _make_native_events(self):
        """Create minimal native context-switch events for Strategy 1."""
        native_in  = [(0.0, 0x1000, 0), (0.5, 0x2000, 1)]
        native_out = [(0.4, 0x1000, 0), (1.0, 0x2000, 1)]
        tid_map    = [(0.0, 0, 0x1000), (0.0, 1, 0x2000)]
        return native_in, native_out, tid_map

    def test_strategy1_builds_segments(self):
        native_in, native_out, tid_map = self._make_native_events()
        events = {
            'thread_switched_in':  native_in,
            'thread_switched_out': native_out,
            'perf_tid_map':        tid_map,
            '_thread_names':       {0: 'main', 1: 'sensor'},
        }
        td = build_trace_data('/fake/path', events)
        self.assertIsInstance(td, TraceData)
        self.assertGreater(len(td.segments), 0)

    def test_strategy1_segments_sorted_by_start_time(self):
        native_in, native_out, tid_map = self._make_native_events()
        events = {
            'thread_switched_in':  native_in,
            'thread_switched_out': native_out,
            'perf_tid_map':        tid_map,
            '_thread_names':       {0: 'main', 1: 'sensor'},
        }
        td = build_trace_data('/fake/path', events)
        starts = [s.start_time for s in td.segments]
        self.assertEqual(starts, sorted(starts))

    def test_strategy6_empty_events_returns_empty_trace(self):
        td = build_trace_data('/fake/path', {})
        self.assertIsInstance(td, TraceData)
        self.assertEqual(len(td.segments), 0)

    def test_strategy2_no_probe_builds_segments(self):
        """Strategy 2: native events with CPU ID, no probe TID map."""
        native_in  = [(0.0, 0x1000, 0), (0.5, 0x2000, 1)]
        native_out = [(0.4, 0x1000, 0), (1.0, 0x2000, 1)]
        events = {
            'thread_switched_in':  native_in,
            'thread_switched_out': native_out,
            '_native_tid_to_name': {0x1000: 'main', 0x2000: 'sensor'},
        }
        td = build_trace_data('/fake/path', events)
        self.assertGreater(len(td.segments), 0)


# ── Binary search viewport query tests ───────────────────────────────────────

class TestViewportQuery(unittest.TestCase):

    def _make_trace_data(self) -> TraceData:
        segs = [
            Segment(0.0, 0.1, 0, 0, 'main', '#58a6ff', True),
            Segment(0.1, 0.3, 0, 1, 'sensor', '#3fb950', True),
            Segment(0.3, 0.6, 0, 0, 'main', '#58a6ff', True),
            Segment(0.6, 1.0, 1, 2, 'idle', '#8b949e', True),
        ]
        return TraceData(segments=segs, total_duration=1.0)

    def test_query_all_segments(self):
        td = self._make_trace_data()
        result = td.query_segments_in_range(0.0, 1.0)
        self.assertEqual(len(result), 4)

    def test_query_partial_range(self):
        td = self._make_trace_data()
        result = td.query_segments_in_range(0.1, 0.4)
        # Should include segments overlapping [0.1, 0.4] (inclusive boundaries)
        self.assertGreater(len(result), 0)
        for seg in result:
            # A segment overlaps [t_start, t_end] when end_time >= t_start AND start_time <= t_end
            self.assertTrue(seg.end_time >= 0.1 and seg.start_time <= 0.4)

    def test_query_empty_range(self):
        td = self._make_trace_data()
        result = td.query_segments_in_range(2.0, 3.0)
        self.assertEqual(len(result), 0)

    def test_query_single_point(self):
        td = self._make_trace_data()
        result = td.query_segments_in_range(0.05, 0.05)
        # Should find the segment at t=0.05 (first segment [0.0, 0.1])
        self.assertGreater(len(result), 0)


# ── Slab block size tests (item 3.5 fix) ──────────────────────────────────────

class TestSlabBlockSize(unittest.TestCase):
    """Tests for TraceData.slab_block_size() / average_slab_block_size(),
    which fix the previous hard-coded 64-byte block-size assumption by
    reading the real per-slab block size emitted via perf_slab_blksz."""

    def test_slab_block_size_fallback_without_events(self):
        td = TraceData(events={})
        self.assertEqual(td.slab_block_size(0), 64)

    def test_average_slab_block_size_fallback_without_events(self):
        td = TraceData(events={})
        self.assertEqual(td.average_slab_block_size(), 64)

    def test_slab_block_size_uses_real_value(self):
        td = TraceData(events={
            'perf_slab_blksz': [(0.0, 0, 32), (0.0, 1, 128)],
        })
        self.assertEqual(td.slab_block_size(0), 32)
        self.assertEqual(td.slab_block_size(1), 128)

    def test_slab_block_size_unknown_slab_falls_back_to_64(self):
        td = TraceData(events={
            'perf_slab_blksz': [(0.0, 0, 32)],
        })
        self.assertEqual(td.slab_block_size(5), 64)

    def test_average_slab_block_size_single_slab(self):
        td = TraceData(events={
            'perf_slab_blksz': [(0.0, 0, 48)],
            'perf_slab_info':  [(0.0, 0, 10)],
        })
        self.assertEqual(td.average_slab_block_size(), 48)

    def test_average_slab_block_size_weighted_by_capacity(self):
        # Slab 0: 32B blocks, 10 total capacity -> 320 bytes
        # Slab 1: 128B blocks, 2 total capacity -> 256 bytes
        # Weighted avg = (320 + 256) / (10 + 2) = 48
        td = TraceData(events={
            'perf_slab_blksz': [(0.0, 0, 32), (0.0, 1, 128)],
            'perf_slab_info':  [(0.0, 0, 10), (0.0, 1, 2)],
        })
        self.assertEqual(td.average_slab_block_size(), 48)

    def test_average_slab_block_size_uses_latest_values(self):
        # Later events for the same slab_idx overwrite earlier ones.
        td = TraceData(events={
            'perf_slab_blksz': [(0.0, 0, 32), (1.0, 0, 64)],
            'perf_slab_info':  [(0.0, 0, 10), (1.0, 0, 10)],
        })
        self.assertEqual(td.average_slab_block_size(), 64)


# ── Layout state tests ────────────────────────────────────────────────────────

class TestLayoutState(unittest.TestCase):

    def test_default_workspace_state_serialization(self):
        from core.domain.models.layout_state import DEFAULT_WORKSPACE_STATE
        d = DEFAULT_WORKSPACE_STATE.to_dict()
        self.assertIn('version', d)
        self.assertIn('panels', d)
        self.assertIn('panel.timeline', d['panels'])

    def test_workspace_state_round_trip(self):
        from core.domain.models.layout_state import DEFAULT_WORKSPACE_STATE, WorkspaceState
        d = DEFAULT_WORKSPACE_STATE.to_dict()
        restored = WorkspaceState.from_dict(d)
        self.assertEqual(restored.version, DEFAULT_WORKSPACE_STATE.version)
        self.assertEqual(
            set(restored.panels.keys()),
            set(DEFAULT_WORKSPACE_STATE.panels.keys()),
        )

    def test_panel_config_constraints_preserved(self):
        from core.domain.models.layout_state import DEFAULT_WORKSPACE_STATE
        cfg = DEFAULT_WORKSPACE_STATE.panels['panel.timeline']
        self.assertGreater(cfg.constraints.min_width, 0)
        self.assertGreater(cfg.constraints.min_height, 0)


if __name__ == '__main__':
    unittest.main()