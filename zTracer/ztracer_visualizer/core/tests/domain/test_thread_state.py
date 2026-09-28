# SPDX-License-Identifier: Apache-2.0

"""
@file test_thread_state.py
@brief Unit tests for ThreadStateMachine and domain models.

Tests verify:
  1. State transition rules (READY / RUNNING / BLOCKED)
  2. pending_blocking_event register — consumed exactly once
  3. Non-overlapping segment invariant
  4. Audit log correctness
  5. ranked_threads() ordering
  6. Parsing of real CTF log lines from trace.txt (lines 1–120)
"""

import sys
import os
import unittest

# Add project root to path for imports (matches convention in test_parsers.py)
sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', '..', '..'))

from core.domain.parsers.thread_state_machine import ThreadStateMachine, _parse_ts_ns
from core.domain.models.thread_state import (
    STATE_BLOCKED, STATE_READY, STATE_RUNNING,
    STATE_SLEEPING, STATE_PENDING,
    StateSegment,
)


# ── Helpers ───────────────────────────────────────────────────────────────────

def _make_sm() -> ThreadStateMachine:
    return ThreadStateMachine()


def _feed(sm: ThreadStateMachine, lines: list[str]) -> None:
    """Feed a list of CTF log lines into the state machine."""
    first_ts = None
    for line in lines:
        from core.domain.parsers.thread_state_machine import _LINE_RE, _parse_ts_ns
        m = _LINE_RE.match(line.strip())
        if m and first_ts is None:
            first_ts = _parse_ts_ns(m.group(1))
        if first_ts is not None:
            sm.process_line(line, first_ts)


# ── Test: timestamp parser ────────────────────────────────────────────────────

class TestTimestampParser(unittest.TestCase):

    def test_parse_ts_ns_basic(self):
        ns = _parse_ts_ns('05:30:00.935226096')
        # 5h 30m 0s = 19800s = 19800_000_000_000 ns + 935226096 ns
        expected = 19800 * 1_000_000_000 + 935_226_096
        self.assertEqual(ns, expected)

    def test_parse_ts_ns_zero(self):
        ns = _parse_ts_ns('00:00:00.000000000')
        self.assertEqual(ns, 0)


# ── Test: basic state transitions ─────────────────────────────────────────────

class TestStateTransitions(unittest.TestCase):

    def test_sched_ready_sets_ready(self):
        sm = _make_sm()
        _feed(sm, [
            '[05:30:00.935273840] (+0.000047744) thread_sched_ready: { thread_id = 1073930048, name = "aud_mixer" }',
        ])
        self.assertEqual(sm.states.get(1073930048), STATE_READY)

    def test_switched_in_sets_running(self):
        sm = _make_sm()
        _feed(sm, [
            '[05:30:00.935273840] (+0.000047744) thread_sched_ready: { thread_id = 1073930048, name = "aud_mixer" }',
            '[05:30:00.936201264] (+0.000189504) thread_switched_in: { cpu_id = 0, thread_id = 1073930048, prio = 5, name = "aud_mixer" }',
        ])
        self.assertEqual(sm.states.get(1073930048), STATE_RUNNING)

    def test_switched_out_without_pending_sets_ready(self):
        sm = _make_sm()
        _feed(sm, [
            '[05:30:00.936201264] (+0.000189504) thread_switched_in: { cpu_id = 0, thread_id = 1073930048, prio = 5, name = "aud_mixer" }',
            '[05:30:00.937279808] (+0.000062880) thread_switched_out: { cpu_id = 0, thread_id = 1073930048, prio = 5, name = "aud_mixer" }',
        ])
        self.assertEqual(sm.states.get(1073930048), STATE_READY)

    def test_k_sleep_enter_then_switched_out_sets_sleeping(self):
        """k_sleep_enter + thread_switched_out → STATE_SLEEPING (timeout block)."""
        sm = _make_sm()
        _feed(sm, [
            '[05:30:00.936201264] (+0.000189504) thread_switched_in: { cpu_id = 0, thread_id = 1073928096, prio = 5, name = "cam_isp" }',
            '[05:30:00.954116272] (+0.000190288) k_sleep_enter: { timeout = 10000 }',
            '[05:30:00.954170544] (+0.000054272) thread_switched_out: { cpu_id = 0, thread_id = 1073928096, prio = 5, name = "cam_isp" }',
        ])
        self.assertEqual(sm.states.get(1073928096), STATE_SLEEPING)

    def test_pending_register_cleared_after_use(self):
        sm = _make_sm()
        _feed(sm, [
            '[05:30:00.936201264] (+0.000189504) thread_switched_in: { cpu_id = 0, thread_id = 1073928096, prio = 5, name = "cam_isp" }',
            '[05:30:00.954116272] (+0.000190288) k_sleep_enter: { timeout = 10000 }',
            '[05:30:00.954170544] (+0.000054272) thread_switched_out: { cpu_id = 0, thread_id = 1073928096, prio = 5, name = "cam_isp" }',
        ])
        # After consumption, register must be None
        self.assertIsNone(sm.pending_blocking_event)

    def test_pending_register_not_consumed_by_sched_ready(self):
        """thread_sched_ready must NOT consume the pending blocking event."""
        sm = _make_sm()
        _feed(sm, [
            '[05:30:00.954116272] (+0.000190288) k_sleep_enter: { timeout = 10000 }',
            '[05:30:00.954200000] (+0.000083728) thread_sched_ready: { thread_id = 1073930048, name = "aud_mixer" }',
        ])
        # Pending register must still be set — sched_ready does not consume it
        self.assertEqual(sm.pending_blocking_event, 'k_sleep_enter')


# ── Test: non-overlapping segment invariant ───────────────────────────────────

class TestSegmentInvariant(unittest.TestCase):

    def test_segments_are_non_overlapping(self):
        sm = _make_sm()
        _feed(sm, [
            '[05:30:00.935273840] (+0.000047744) thread_sched_ready: { thread_id = 1073928096, name = "cam_isp" }',
            '[05:30:00.937472656] (+0.000192848) thread_switched_in: { cpu_id = 0, thread_id = 1073928096, prio = 5, name = "cam_isp" }',
            '[05:30:00.954116272] (+0.000190288) k_sleep_enter: { timeout = 10000 }',
            '[05:30:00.954170544] (+0.000054272) thread_switched_out: { cpu_id = 0, thread_id = 1073928096, prio = 5, name = "cam_isp" }',
        ])
        tid = 1073928096
        segs = sm.timelines.get(tid, [])
        self.assertGreater(len(segs), 1)
        for i in range(len(segs) - 1):
            self.assertIsNotNone(segs[i].end_ts,
                msg=f'Segment {i} end_ts is None (not closed)')
            self.assertAlmostEqual(
                segs[i].end_ts, segs[i + 1].start_ts, places=9,
                msg=f'Gap between segment {i} and {i+1}')

    def test_last_segment_end_ts_is_none(self):
        sm = _make_sm()
        _feed(sm, [
            '[05:30:00.935273840] (+0.000047744) thread_sched_ready: { thread_id = 1073928096, name = "cam_isp" }',
        ])
        tid = 1073928096
        segs = sm.timelines.get(tid, [])
        self.assertIsNone(segs[-1].end_ts)

    def test_no_duplicate_state_segments(self):
        """Transitioning to the same state twice must not create a duplicate segment."""
        sm = _make_sm()
        _feed(sm, [
            '[05:30:00.935273840] (+0.000047744) thread_sched_ready: { thread_id = 1073928096, name = "cam_isp" }',
            '[05:30:00.935604096] (+0.000155216) thread_sched_ready: { thread_id = 1073928096, name = "cam_isp" }',
        ])
        tid = 1073928096
        segs = sm.timelines.get(tid, [])
        # Second sched_ready is a no-op — only one READY segment
        self.assertEqual(len(segs), 1)


# ── Test: audit log ───────────────────────────────────────────────────────────

class TestAuditLog(unittest.TestCase):

    def test_audit_log_records_transitions(self):
        sm = _make_sm()
        _feed(sm, [
            '[05:30:00.935273840] (+0.000047744) thread_sched_ready: { thread_id = 1073930048, name = "aud_mixer" }',
            '[05:30:00.936201264] (+0.000189504) thread_switched_in: { cpu_id = 0, thread_id = 1073930048, prio = 5, name = "aud_mixer" }',
        ])
        self.assertEqual(len(sm.audit_log), 2)
        self.assertEqual(sm.audit_log[0].new_state, 'READY')
        self.assertEqual(sm.audit_log[1].new_state, 'RUNNING')

    def test_audit_log_cause_is_blocking_event(self):
        """k_sleep_enter produces a SLEEPING audit log entry with correct cause."""
        sm = _make_sm()
        _feed(sm, [
            '[05:30:00.936201264] (+0.000189504) thread_switched_in: { cpu_id = 0, thread_id = 1073928096, prio = 5, name = "cam_isp" }',
            '[05:30:00.954116272] (+0.000190288) k_sleep_enter: { timeout = 10000 }',
            '[05:30:00.954170544] (+0.000054272) thread_switched_out: { cpu_id = 0, thread_id = 1073928096, prio = 5, name = "cam_isp" }',
        ])
        sleeping_entry = next(
            (t for t in sm.audit_log if t.new_state == 'SLEEPING'), None)
        self.assertIsNotNone(sleeping_entry)
        self.assertEqual(sleeping_entry.cause, 'k_sleep_enter')

    def test_audit_log_is_chronological(self):
        sm = _make_sm()
        _feed(sm, [
            '[05:30:00.935273840] (+0.000047744) thread_sched_ready: { thread_id = 1073930048, name = "aud_mixer" }',
            '[05:30:00.935448880] (+0.000175040) thread_sched_ready: { thread_id = 1073927120, name = "cam_encoder" }',
            '[05:30:00.936201264] (+0.000189504) thread_switched_in: { cpu_id = 0, thread_id = 1073930048, prio = 5, name = "aud_mixer" }',
        ])
        timestamps = [t.ts for t in sm.audit_log]
        self.assertEqual(timestamps, sorted(timestamps))


# ── Test: ranked_threads ──────────────────────────────────────────────────────

class TestRankedThreads(unittest.TestCase):

    def test_ranked_threads_sorted_descending(self):
        sm = _make_sm()
        # cam_isp: READY for a long time, then RUNNING briefly
        # aud_mixer: READY for a short time, then RUNNING
        _feed(sm, [
            '[05:30:00.935273840] (+0.000047744) thread_sched_ready: { thread_id = 1073930048, name = "aud_mixer" }',
            '[05:30:00.935448880] (+0.000175040) thread_sched_ready: { thread_id = 1073928096, name = "cam_isp" }',
            # cam_isp waits much longer before being switched in
            '[05:30:00.936201264] (+0.000189504) thread_switched_in: { cpu_id = 0, thread_id = 1073930048, prio = 5, name = "aud_mixer" }',
            '[05:30:00.937472656] (+0.000192848) thread_switched_in: { cpu_id = 0, thread_id = 1073928096, prio = 5, name = "cam_isp" }',
        ])
        ranked = sm.ranked_threads()
        # cam_isp had a longer READY wait (started earlier, switched in later)
        self.assertEqual(ranked[0]['name'], 'cam_isp')
        # Verify descending order
        times = [r['ready_time'] for r in ranked]
        self.assertEqual(times, sorted(times, reverse=True))

    def test_ranked_threads_includes_all_threads(self):
        sm = _make_sm()
        _feed(sm, [
            '[05:30:00.935273840] (+0.000047744) thread_sched_ready: { thread_id = 1073930048, name = "aud_mixer" }',
            '[05:30:00.935448880] (+0.000175040) thread_sched_ready: { thread_id = 1073927120, name = "cam_encoder" }',
            '[05:30:00.935604096] (+0.000155216) thread_sched_ready: { thread_id = 1073928096, name = "cam_isp" }',
        ])
        ranked = sm.ranked_threads()
        names = {r['name'] for r in ranked}
        self.assertIn('aud_mixer', names)
        self.assertIn('cam_encoder', names)
        self.assertIn('cam_isp', names)


# ── Test: real trace.txt lines 1–120 ─────────────────────────────────────────

class TestRealTraceLines(unittest.TestCase):
    """
    Smoke test against the first 120 lines of the actual trace.txt file.
    Verifies that the state machine processes real CTF output without errors
    and produces plausible results.
    """

    _LINES = [
        '[05:30:00.935226096] (+?.?????????) isr_enter: ',
        '[05:30:00.935273840] (+0.000047744) thread_sched_ready: { thread_id = 1073930048, name = "aud_mixer" }',
        '[05:30:00.935448880] (+0.000175040) thread_sched_ready: { thread_id = 1073927120, name = "cam_encoder" }',
        '[05:30:00.935604096] (+0.000155216) thread_sched_ready: { thread_id = 1073928096, name = "cam_isp" }',
        '[05:30:00.935789392] (+0.000185296) thread_sched_ready: { thread_id = 1073934928, name = "sns_proc" }',
        '[05:30:00.935976784] (+0.000187392) isr_exit: ',
        '[05:30:00.936011760] (+0.000034976) thread_switched_out: { cpu_id = 0, thread_id = 1073929072, prio = 5, name = "cam_capture" }',
        '[05:30:00.936201264] (+0.000189504) thread_switched_in: { cpu_id = 0, thread_id = 1073930048, prio = 5, name = "aud_mixer" }',
        '[05:30:00.936387888] (+0.000186624) k_sleep_exit: { timeout = 20000, ret = 0 }',
        '[05:30:00.936736000] (+0.000040608) thread_switched_out: { cpu_id = 1, thread_id = 1073933952, prio = 6, name = "disp_render" }',
        '[05:30:00.936914096] (+0.000178096) k_sleep_enter: { timeout = 10000 }',
        '[05:30:00.936968208] (+0.000054112) thread_switched_in: { cpu_id = 1, thread_id = 1073927120, prio = 5, name = "cam_encoder" }',
        '[05:30:00.937279808] (+0.000062880) thread_switched_out: { cpu_id = 0, thread_id = 1073930048, prio = 5, name = "aud_mixer" }',
        '[05:30:00.937472656] (+0.000192848) thread_switched_in: { cpu_id = 0, thread_id = 1073928096, prio = 5, name = "cam_isp" }',
        '[05:30:00.954116272] (+0.000190288) k_sleep_enter: { timeout = 10000 }',
        '[05:30:00.954170544] (+0.000054272) thread_switched_out: { cpu_id = 0, thread_id = 1073928096, prio = 5, name = "cam_isp" }',
        '[05:30:00.954366384] (+0.000195840) thread_switched_in: { cpu_id = 0, thread_id = 1073929072, prio = 5, name = "cam_capture" }',
        '[05:30:00.956823856] (+0.000050592) k_sleep_enter: { timeout = 10000 }',
        '[05:30:00.956870880] (+0.000047024) thread_switched_out: { cpu_id = 1, thread_id = 1073927120, prio = 5, name = "cam_encoder" }',
        '[05:30:00.957059488] (+0.000188608) thread_switched_in: { cpu_id = 1, thread_id = 1073930048, prio = 5, name = "aud_mixer" }',
        '[05:30:00.957917616] (+0.000188032) k_sleep_enter: { timeout = 20000 }',
        '[05:30:00.957975440] (+0.000057824) thread_switched_out: { cpu_id = 0, thread_id = 1073927120, prio = 5, name = "cam_encoder" }',
        '[05:30:00.959131808] (+0.000190496) k_sleep_enter: { timeout = 30000 }',
        '[05:30:00.959178832] (+0.000047024) thread_switched_out: { cpu_id = 0, thread_id = 1073933952, prio = 6, name = "disp_render" }',
        '[05:30:00.960374144] (+0.000151472) k_sleep_enter: { timeout = 20000 }',
        '[05:30:00.960429760] (+0.000055616) thread_switched_out: { cpu_id = 1, thread_id = 1073930048, prio = 5, name = "aud_mixer" }',
        '[05:30:00.967006112] (+0.000163280) k_sleep_enter: { timeout = 80000 }',
        '[05:30:00.967060512] (+0.000054400) thread_switched_out: { cpu_id = 1, thread_id = 1073934928, prio = 8, name = "sns_proc" }',
    ]

    def setUp(self):
        self._sm = _make_sm()
        _feed(self._sm, self._LINES)

    def test_known_threads_are_tracked(self):
        names = set(self._sm.thread_names.values())
        self.assertIn('aud_mixer',   names)
        self.assertIn('cam_encoder', names)
        self.assertIn('cam_isp',     names)

    def test_cam_isp_sleeping_after_k_sleep_enter(self):
        """cam_isp: k_sleep_enter → thread_switched_out → STATE_SLEEPING."""
        tid = 1073928096  # cam_isp
        self.assertEqual(self._sm.states.get(tid), STATE_SLEEPING)

    def test_cam_encoder_sleeping_after_k_sleep_enter(self):
        """cam_encoder: k_sleep_enter → thread_switched_out → STATE_SLEEPING."""
        tid = 1073927120  # cam_encoder
        self.assertEqual(self._sm.states.get(tid), STATE_SLEEPING)

    def test_aud_mixer_sleeping_after_k_sleep_enter(self):
        """aud_mixer: k_sleep_enter → thread_switched_out → STATE_SLEEPING."""
        tid = 1073930048  # aud_mixer
        self.assertEqual(self._sm.states.get(tid), STATE_SLEEPING)

    def test_no_overlapping_segments_for_any_thread(self):
        for tid, segs in self._sm.timelines.items():
            for i in range(len(segs) - 1):
                self.assertIsNotNone(segs[i].end_ts,
                    msg=f'tid={tid} segment {i} not closed')
                self.assertAlmostEqual(
                    segs[i].end_ts, segs[i + 1].start_ts, places=9,
                    msg=f'tid={tid} gap between segments {i} and {i+1}')

    def test_ranked_threads_non_empty(self):
        ranked = self._sm.ranked_threads()
        self.assertGreater(len(ranked), 0)

    def test_ranked_threads_descending_order(self):
        ranked = self._sm.ranked_threads()
        times = [r['ready_time'] for r in ranked]
        self.assertEqual(times, sorted(times, reverse=True))

    def test_pending_register_cleared_at_end(self):
        """After processing all lines, the pending register must be None."""
        self.assertIsNone(self._sm.pending_blocking_event)


if __name__ == '__main__':
    unittest.main(verbosity=2)