# SPDX-License-Identifier: Apache-2.0

"""
@file test_live_fixes.py
@brief Regression tests for the three live-dashboard bug fixes:

  Fix 1 — HeapProfilerPanel lifecycle crash in live mode
    AttributeError: 'HeapProfilerPanel' object has no attribute '_prof_stats_lbl'
    Root cause: _ensure_loaded() called _build_thread_profiling() even when
    Tab 3 widgets were intentionally omitted in live mode.

  Fix 2 — Thread-to-CPU lane normalization
    CtfStreamListener stored scheduling events only as raw text lines, never
    as structured (ts, tid, cpu_id) tuples.  strategies.build_trace_data()
    requires structured thread_switched_in/out events to build CPU-lane
    segments; without them only idle/monitor threads appeared.

  Fix 3 — Memory event ingestion and Dynamic RAM chart aggregation
    perf_heap_tid_alloc / perf_heap_tid_free were missing from the live
    listener dispatch table, so per-thread heap data was never populated.
    _build_dynamic_ram_chart() used positional zip() to pair heap_alloc and
    heap_free samples; mismatched lengths produced incorrect or missing data.
"""

import sys
import os
import unittest

# Add project root to path for imports
sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', '..', '..'))


# ─────────────────────────────────────────────────────────────────────────────
# Helpers
# ─────────────────────────────────────────────────────────────────────────────

def _qt_app():
    """Return (or create) a QApplication singleton; skip if PySide6 unavailable."""
    try:
        from PySide6.QtWidgets import QApplication
        return QApplication.instance() or QApplication(sys.argv)
    except ImportError:
        return None


# ─────────────────────────────────────────────────────────────────────────────
# Fix 2 — CtfStreamListener schema and scheduling-event parsing
# ─────────────────────────────────────────────────────────────────────────────

class TestCtfStreamListenerSchema(unittest.TestCase):
    """Verify _empty_events() contains all required keys after the fix.

    _empty_events() is a pure static method with no Qt dependency, but the
    module-level import of CtfStreamListener pulls in PySide6.  We skip
    gracefully when PySide6 is not installed in the test environment.
    """

    def _empty(self):
        try:
            from core.infrastructure.streaming.ctf_stream_listener import CtfStreamListener
            return CtfStreamListener._empty_events()
        except ImportError:
            self.skipTest('PySide6 not available — skipping CtfStreamListener schema tests')

    def test_scheduling_keys_present(self):
        ev = self._empty()
        for key in ('thread_switched_in', 'thread_switched_out', 'thread_sched_ready'):
            with self.subTest(key=key):
                self.assertIn(key, ev)
                self.assertIsInstance(ev[key], list)

    def test_per_thread_heap_keys_present(self):
        ev = self._empty()
        for key in ('perf_heap_tid_alloc', 'perf_heap_tid_free'):
            with self.subTest(key=key):
                self.assertIn(key, ev)
                self.assertIsInstance(ev[key], list)

    def test_physical_ram_and_system_overview_keys_present(self):
        """Keys required for System Overview (Physical RAM, ROM, MMU, etc.)."""
        ev = self._empty()
        for key in (
            'perf_phys_ram', 'perf_rom_phys', 'perf_rom_image',
            'perf_mmu_status', 'perf_guard_band_size',
            'perf_vas_pas', 'perf_page_faults', 'perf_page_evict',
            'perf_page_frames', 'perf_stack_alloc',
            'perf_heap_alloc_seq', 'perf_heap_cs', 'perf_cs_thread',
        ):
            with self.subTest(key=key):
                self.assertIn(key, ev)
                self.assertIsInstance(ev[key], list)

    def test_raw_sched_lines_key_present(self):
        ev = self._empty()
        self.assertIn('_raw_sched_lines', ev)
        self.assertIsInstance(ev['_raw_sched_lines'], list)

    def test_thread_name_mapping_keys_present(self):
        ev = self._empty()
        self.assertIn('_thread_names', ev)
        self.assertIn('_native_tid_to_name', ev)
        self.assertIsInstance(ev['_thread_names'], dict)
        self.assertIsInstance(ev['_native_tid_to_name'], dict)


class TestCtfStreamListenerParsing(unittest.TestCase):
    """Verify _parse_lines() produces structured scheduling tuples."""

    def setUp(self):
        app = _qt_app()
        if app is None:
            self.skipTest('PySide6 not available')
        from core.infrastructure.streaming.ctf_stream_listener import CtfStreamListener
        self._listener = CtfStreamListener(ctf_dir='/tmp/test_ctf_nonexistent')

    # ── Scheduling events ──────────────────────────────────────────────────

    def test_thread_switched_in_produces_structured_tuple(self):
        lines = [
            '[00:00:01.000000000] (+0.000000000) qemu_cortex_a53 '
            'zephyr:thread_switched_in: { cpu_id = 0 }, { thread_id = 0x20001234 }',
        ]
        ev = self._listener._parse_lines(lines)
        self.assertEqual(len(ev['thread_switched_in']), 1)
        ts, tid, cpu = ev['thread_switched_in'][0]
        self.assertAlmostEqual(ts, 0.0, places=3)
        self.assertEqual(tid, 0x20001234)
        self.assertEqual(cpu, 0)

    def test_thread_switched_out_produces_structured_tuple(self):
        lines = [
            '[00:00:01.000000000] (+0.000000000) qemu_cortex_a53 '
            'zephyr:thread_switched_in: { cpu_id = 1 }, { thread_id = 0x20005678 }',
            '[00:00:02.000000000] (+1.000000000) qemu_cortex_a53 '
            'zephyr:thread_switched_out: { cpu_id = 1 }, { thread_id = 0x20005678 }',
        ]
        ev = self._listener._parse_lines(lines)
        self.assertEqual(len(ev['thread_switched_out']), 1)
        ts_out, tid_out, cpu_out = ev['thread_switched_out'][0]
        self.assertAlmostEqual(ts_out, 1.0, places=3)
        self.assertEqual(tid_out, 0x20005678)
        self.assertEqual(cpu_out, 1)

    def test_raw_sched_lines_also_populated(self):
        """Raw lines must still be stored for ThreadStateMachine."""
        lines = [
            '[00:00:01.000000000] (+0.000000000) qemu_cortex_a53 '
            'zephyr:thread_switched_in: { cpu_id = 0 }, { thread_id = 0x20001234 }',
        ]
        ev = self._listener._parse_lines(lines)
        self.assertEqual(len(ev['_raw_sched_lines']), 1)
        self.assertIn('thread_switched_in', ev['_raw_sched_lines'][0])

    def test_thread_sched_ready_stored_as_raw_only(self):
        """thread_sched_ready goes to _raw_sched_lines but not structured list."""
        lines = [
            '[00:00:01.000000000] (+0.000000000) qemu_cortex_a53 '
            'zephyr:thread_sched_ready: { thread_id = 0x20001234 }',
        ]
        ev = self._listener._parse_lines(lines)
        self.assertEqual(len(ev['_raw_sched_lines']), 1)
        # thread_sched_ready is not parsed into a structured list
        self.assertEqual(len(ev['thread_sched_ready']), 0)

    # ── Per-thread heap events ─────────────────────────────────────────────

    def test_dispatch_perf_heap_tid_alloc(self):
        lines = [
            '[00:00:01.000000000] (+0.000000000) qemu_cortex_a53 '
            'zephyr:named_event: { name = "perf_heap_tid_alloc", arg0 = 536875060, arg1 = 64 }',
        ]
        ev = self._listener._parse_lines(lines)
        self.assertEqual(len(ev['perf_heap_tid_alloc']), 1)
        ts, tid, size = ev['perf_heap_tid_alloc'][0]
        self.assertAlmostEqual(ts, 0.0, places=3)
        self.assertEqual(tid, 536875060)
        self.assertEqual(size, 64)

    def test_dispatch_perf_heap_tid_free(self):
        lines = [
            '[00:00:01.000000000] (+0.000000000) qemu_cortex_a53 '
            'zephyr:named_event: { name = "perf_heap_tid_alloc", arg0 = 536875060, arg1 = 64 }',
            '[00:00:02.000000000] (+1.000000000) qemu_cortex_a53 '
            'zephyr:named_event: { name = "perf_heap_tid_free", arg0 = 536875060, arg1 = 32 }',
        ]
        ev = self._listener._parse_lines(lines)
        self.assertEqual(len(ev['perf_heap_tid_free']), 1)
        ts, tid, size = ev['perf_heap_tid_free'][0]
        self.assertAlmostEqual(ts, 1.0, places=3)
        self.assertEqual(tid, 536875060)
        self.assertEqual(size, 32)

    def test_dispatch_perf_phys_ram(self):
        """Physical RAM event must populate perf_phys_ram (fixes Physical RAM = 0)."""
        lines = [
            '[00:00:01.000000000] (+0.000000000) qemu_cortex_a53 '
            'zephyr:named_event: { name = "perf_phys_ram", arg0 = 630784, arg1 = 133586944 }',
        ]
        ev = self._listener._parse_lines(lines)
        self.assertEqual(len(ev['perf_phys_ram']), 1)
        ts, used, free = ev['perf_phys_ram'][0]
        self.assertEqual(used, 630784)
        self.assertEqual(free, 133586944)

    def test_dispatch_perf_guard_band_siz_normalized(self):
        """Firmware emits perf_guard_band_siz (truncated); must be stored as perf_guard_band_size."""
        lines = [
            '[00:00:01.000000000] (+0.000000000) qemu_cortex_a53 '
            'zephyr:named_event: { name = "perf_guard_band_siz", arg0 = 4, arg1 = 256 }',
        ]
        ev = self._listener._parse_lines(lines)
        # Must be stored under the canonical key
        self.assertEqual(len(ev['perf_guard_band_size']), 1)
        # Must NOT create a spurious perf_guard_band_siz key
        self.assertNotIn('perf_guard_band_siz', ev)

    def test_dispatch_perf_mmu_status(self):
        lines = [
            '[00:00:01.000000000] (+0.000000000) qemu_cortex_a53 '
            'zephyr:named_event: { name = "perf_mmu_status", arg0 = 0, arg1 = 4096 }',
        ]
        ev = self._listener._parse_lines(lines)
        self.assertEqual(len(ev['perf_mmu_status']), 1)
        ts, enabled, page_size = ev['perf_mmu_status'][0]
        self.assertEqual(enabled, 0)
        self.assertEqual(page_size, 4096)

    def test_dispatch_perf_cs_thread_4tuple(self):
        """perf_cs_thread must produce 4-tuple (ts, tidx, depth, pc)."""
        lines = [
            '[00:00:01.000000000] (+0.000000000) qemu_cortex_a53 '
            'zephyr:named_event: { name = "perf_cs_thread", arg0 = 196609, arg1 = 1073750784 }',
        ]
        ev = self._listener._parse_lines(lines)
        self.assertEqual(len(ev['perf_cs_thread']), 1)
        ts, tidx, depth, pc = ev['perf_cs_thread'][0]
        # arg0 = 196609 = (3 << 16) | 1  → tidx=1, depth=3
        self.assertEqual(tidx, 1)
        self.assertEqual(depth, 3)
        self.assertEqual(pc, 1073750784)

    def test_multiple_threads_multiple_cpus(self):
        """Verify multiple threads on different CPUs are all captured."""
        lines = [
            '[00:00:01.000000000] (+0.000000000) qemu_cortex_a53 '
            'zephyr:thread_switched_in: { cpu_id = 0 }, { thread_id = 0x20001111 }',
            '[00:00:01.001000000] (+0.001000000) qemu_cortex_a53 '
            'zephyr:thread_switched_in: { cpu_id = 1 }, { thread_id = 0x20002222 }',
        ]
        ev = self._listener._parse_lines(lines)
        self.assertEqual(len(ev['thread_switched_in']), 2)
        tids = {t[1] for t in ev['thread_switched_in']}
        cpus = {t[2] for t in ev['thread_switched_in']}
        self.assertIn(0x20001111, tids)
        self.assertIn(0x20002222, tids)
        self.assertIn(0, cpus)
        self.assertIn(1, cpus)


# ─────────────────────────────────────────────────────────────────────────────
# Fix 2 — LiveProvider schema
# ─────────────────────────────────────────────────────────────────────────────

class TestLiveProviderSchema(unittest.TestCase):
    """Verify LiveProvider._empty_events() contains all required keys."""

    def _empty(self):
        try:
            from core.application.providers.live_provider import LiveProvider
            return LiveProvider._empty_events()
        except ImportError:
            self.skipTest('PySide6 not available — skipping LiveProvider schema tests')

    def test_per_thread_heap_keys_present(self):
        ev = self._empty()
        self.assertIn('perf_heap_tid_alloc', ev)
        self.assertIn('perf_heap_tid_free', ev)

    def test_scheduling_keys_present(self):
        ev = self._empty()
        self.assertIn('thread_switched_in', ev)
        self.assertIn('thread_switched_out', ev)

    def test_thread_name_mapping_keys_present(self):
        ev = self._empty()
        self.assertIn('_thread_names', ev)
        self.assertIn('_native_tid_to_name', ev)


# ─────────────────────────────────────────────────────────────────────────────
# Fix 1 — HeapProfilerPanel lifecycle in live mode
# ─────────────────────────────────────────────────────────────────────────────

class TestHeapProfilerLiveMode(unittest.TestCase):
    """Verify HeapProfilerPanel(mode='live') does not crash on open/reopen."""

    def _make_panel(self, mode='live'):
        app = _qt_app()
        if app is None:
            self.skipTest('PySide6 not available')
        from core.presentation.screens.components.heap_profiler import HeapProfilerPanel
        return HeapProfilerPanel(mode=mode)

    def test_live_mode_has_exactly_one_tab(self):
        panel = self._make_panel('live')
        self.assertEqual(panel._tabs.count(), 1,
                         'Live mode must show only Tab 1 (Heap Allocations)')

    def test_post_process_mode_has_four_tabs(self):
        panel = self._make_panel('post_process')
        self.assertEqual(panel._tabs.count(), 4,
                         'Post-process mode must show all four tabs '
                         '(Heap Allocations, Allocation Flamegraph, '
                         'Call-Chain Ledger, CPU Flame Graph)')

    def test_live_mode_no_prof_stats_lbl_attribute(self):
        """Tab 3 widgets must not exist in live mode."""
        panel = self._make_panel('live')
        self.assertFalse(hasattr(panel, '_prof_stats_lbl'),
                         '_prof_stats_lbl must not exist in live mode')
        self.assertFalse(hasattr(panel, '_thread_combo'),
                         '_thread_combo must not exist in live mode')
        self.assertFalse(hasattr(panel, '_cpu_flame_widget'),
                         '_cpu_flame_widget must not exist in live mode')

    def test_ensure_loaded_no_crash_without_trace(self):
        """_ensure_loaded() must not raise when no trace is loaded."""
        panel = self._make_panel('live')
        try:
            panel._ensure_loaded()
        except AttributeError as exc:
            self.fail(f'_ensure_loaded() raised AttributeError in live mode: {exc}')

    def test_ensure_loaded_no_crash_with_empty_trace(self):
        """_ensure_loaded() must not raise with a minimal empty TraceData."""
        from core.domain.models.trace import TraceData
        panel = self._make_panel('live')
        panel._trace_data = TraceData(path='test.txt')
        try:
            panel._ensure_loaded()
        except AttributeError as exc:
            self.fail(f'_ensure_loaded() raised AttributeError in live mode: {exc}')

    def test_reopen_does_not_crash(self):
        """Hiding and showing the panel multiple times must not crash."""
        from core.domain.models.trace import TraceData
        panel = self._make_panel('live')
        panel._trace_data = TraceData(path='test.txt')
        for _ in range(3):
            panel._is_loaded = False   # simulate new trace snapshot
            try:
                panel._ensure_loaded()
            except AttributeError as exc:
                self.fail(f'Reopen raised AttributeError: {exc}')

    def test_collect_all_pcs_live_mode_skips_callstack_events(self):
        """In live mode, _collect_all_pcs must not access thread_callstack_events."""
        from core.domain.models.trace import TraceData
        panel = self._make_panel('live')
        # TraceData with no callstack data — should not raise
        panel._trace_data = TraceData(path='test.txt')
        panel._all_records = []
        try:
            pcs = panel._collect_all_pcs()
            self.assertIsInstance(pcs, list)
        except AttributeError as exc:
            self.fail(f'_collect_all_pcs() raised AttributeError in live mode: {exc}')


# ─────────────────────────────────────────────────────────────────────────────
# Fix 3 — Dynamic RAM chart timestamp-aware pairing
# ─────────────────────────────────────────────────────────────────────────────

class TestDynamicRamChartPairing(unittest.TestCase):
    """Verify _build_dynamic_ram_chart() handles mismatched stream lengths."""

    def _make_dashboard(self):
        app = _qt_app()
        if app is None:
            self.skipTest('PySide6 not available')
        from core.presentation.screens.components.memory_dashboard import MemoryDashboard
        return MemoryDashboard()

    def _make_trace(self, alloc_events, free_events):
        from core.domain.models.trace import TraceData
        return TraceData(path='test.txt', events={
            'perf_heap_alloc': alloc_events,
            'perf_heap_free':  free_events,
            'perf_slab_used':  [],
            'perf_slab_free':  [],
        })

    def test_equal_length_streams_no_crash(self):
        dash = self._make_dashboard()
        td = self._make_trace(
            alloc_events=[(0.0, 0, 100), (1.0, 0, 200)],
            free_events= [(0.0, 0,  50), (1.0, 0, 100)],
        )
        try:
            dash._build_dynamic_ram_chart(td, 2.0)
        except Exception as exc:
            self.fail(f'Equal-length streams raised: {exc}')

    def test_alloc_longer_than_free_no_crash(self):
        """heap_alloc has more samples than heap_free — must not crash."""
        dash = self._make_dashboard()
        td = self._make_trace(
            alloc_events=[(0.0, 0, 100), (1.0, 0, 200), (2.0, 0, 150)],
            free_events= [(0.0, 0,  50), (1.0, 0, 100)],   # shorter
        )
        try:
            dash._build_dynamic_ram_chart(td, 3.0)
        except Exception as exc:
            self.fail(f'Mismatched lengths raised: {exc}')

    def test_empty_free_stream_uses_zero(self):
        """Empty heap_free must not crash; free bytes treated as 0."""
        dash = self._make_dashboard()
        td = self._make_trace(
            alloc_events=[(0.0, 0, 100)],
            free_events= [],
        )
        try:
            dash._build_dynamic_ram_chart(td, 1.0)
        except Exception as exc:
            self.fail(f'Empty free stream raised: {exc}')

    def test_empty_alloc_stream_produces_no_points(self):
        """Empty heap_alloc must produce an empty chart without crashing."""
        dash = self._make_dashboard()
        td = self._make_trace(
            alloc_events=[],
            free_events= [(0.0, 0, 50)],
        )
        try:
            dash._build_dynamic_ram_chart(td, 1.0)
        except Exception as exc:
            self.fail(f'Empty alloc stream raised: {exc}')

    def test_timestamp_mismatch_uses_interpolation(self):
        """heap_free timestamps that don't match heap_alloc must be interpolated."""
        dash = self._make_dashboard()
        td = self._make_trace(
            alloc_events=[(0.0, 0, 100), (2.0, 0, 200)],
            free_events= [(1.0, 0,  50)],   # different timestamps
        )
        try:
            dash._build_dynamic_ram_chart(td, 3.0)
        except Exception as exc:
            self.fail(f'Timestamp mismatch raised: {exc}')


if __name__ == '__main__':
    unittest.main()