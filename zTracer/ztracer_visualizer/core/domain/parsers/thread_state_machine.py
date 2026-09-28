# SPDX-License-Identifier: Apache-2.0

"""
@file thread_state_machine.py
@brief Pure-domain thread state machine — zero UI dependencies.

Processes a stream of CTF trace events and maintains:
  - Per-thread current state (RUNNING / READY / SLEEPING / PENDING / SUSPENDED / DEAD)
  - Per-thread non-overlapping StateSegment history
  - Chronological global audit log of every transition

Algorithm overview
──────────────────

  1. Explicit blocking attribution (highest priority)
     When thread_sched_pend fires it carries an explicit thread_id.
     The state machine stores the pending cause in _tid_pending[tid] and
     consumes it at the next thread_switched_out for that thread.
     This gives 100% exact attribution with no SMP race condition.

  2. Timestamp-proximity blocking attribution (fallback)
     Blocking events like k_sleep_enter, mutex_lock_blocking, and
     semaphore_take_blocking carry no thread_id.  They are stored in
     _last_blocking_ev with their timestamp.  When thread_switched_out
     fires within a 1 ms window of the last blocking event, the cause is
     consumed and the thread transitions to STATE_SLEEPING or STATE_PENDING.
     This is a heuristic that works well on single-core and lightly loaded
     SMP systems.  The true fix (Phase 2) is to add cpu_id to blocking
     events in ctf_top.c.

  3. Retroactive correction (implicit blocking fallback)
     When thread_switched_out fires with no blocking event in the window,
     the thread is tentatively marked STATE_READY (preempted heuristic).
     If thread_sched_ready later fires for that thread before its next
     thread_switched_in, the tentative segment is retroactively corrected
     to STATE_PENDING (implicit_block).  This handles the case where
     CONFIG_TRACING_MUTEX / CONFIG_TRACING_SEMAPHORE are disabled.

     Proof of correctness:
       A preempted thread stays in the ready queue — the scheduler never
       emits thread_sched_ready for it again (it was never removed).
       A blocked thread is removed from the ready queue and re-added when
       the blocking condition clears, which always triggers thread_sched_ready.
       Therefore: thread_sched_ready before next switch-in ⟹ was blocked.

  4. Non-overlapping segment invariant
     When a new segment opens, the previous segment for that thread is
     closed at the exact same timestamp.

  5. Zero UI dependencies
     This module imports only from core.domain.models.thread_state.
     It can be unit-tested without a Qt application context.

Backward compatibility
──────────────────────
  The property pending_blocking_event is kept for backward compatibility
  with existing tests and external code.  It returns _last_blocking_ev.
"""

from __future__ import annotations

import re
from typing import Dict, List, Optional, Set

from ..models.thread_state import (
    STATE_BLOCKED, STATE_READY, STATE_RUNNING,
    STATE_SLEEPING, STATE_PENDING, STATE_SUSPENDED, STATE_DEAD,
    STATE_NAMES, BLOCKING_EVENTS, BLOCKING_EVENT_STATE,
    StateSegment, Transition,
)

# ── CTF line regex ─────────────────────────────────────────────────────────────
# Matches: [HH:MM:SS.nnnnnnnnn] (+delta) event_name: { ... }
_LINE_RE = re.compile(
    r'^\[(\d{2}:\d{2}:\d{2}\.\d+)\]\s+'   # group 1: absolute timestamp
    r'\([^)]+\)\s+'                         # delta (ignored)
    r'([a-zA-Z_][a-zA-Z0-9_]*)'            # group 2: event name
    r'(?::\s*\{([^}]*)\})?'                # group 3: optional args block
)

# Matches key=value pairs inside the args block
_KV_RE = re.compile(r'(\w+)\s*=\s*(?:"([^"]*)"|([\-\d]+))')

# Maximum time gap (seconds) between a blocking event and the subsequent
# thread_switched_out for them to be considered causally related.
# 1 ms is tight enough to exclude cross-CPU interference in typical workloads
# where ISR latency is ~200 µs.
_BLOCKING_WINDOW_S: float = 0.001


def _parse_ts_ns(ts_str: str) -> int:
    """Convert 'HH:MM:SS.nnnnnnnnn' to integer nanoseconds."""
    h, m, rest = ts_str.split(':')
    s, ns_str = rest.split('.')
    ns_str = ns_str.ljust(9, '0')[:9]
    return (int(h) * 3600 + int(m) * 60 + int(s)) * 1_000_000_000 + int(ns_str)


def _parse_args(args_str: str) -> dict:
    """Parse 'key = "val", key2 = 42' into a dict."""
    result = {}
    for m in _KV_RE.finditer(args_str or ''):
        key = m.group(1)
        val = m.group(2) if m.group(2) is not None else m.group(3)
        result[key] = val
    return result


# ── ThreadStateMachine ─────────────────────────────────────────────────────────

class ThreadStateMachine:
    """
    Stateful processor for CTF thread scheduling events.

    Usage:
        sm = ThreadStateMachine()
        for line in open('trace.txt'):
            sm.process_line(line, first_ts_ns)
        # Access sm.timelines, sm.audit_log, sm.thread_names
    """

    def __init__(self) -> None:
        # Current state per thread
        self.states:       Dict[int, int] = {}          # tid → STATE_*
        self.thread_names: Dict[int, str] = {}          # tid → name
        self.last_event:   Dict[int, str] = {}          # tid → last event name

        # ── Blocking attribution: timestamp-proximity approach ─────────────────
        # Stores the most recent blocking event name and its timestamp.
        # Consumed by the next thread_switched_out within _BLOCKING_WINDOW_S.
        self._last_blocking_ev:  Optional[str] = None
        self._last_blocking_ts:  float         = 0.0

        # ── Blocking attribution: explicit thread_id approach ─────────────────
        # Populated by thread_sched_pend which carries an explicit thread_id.
        # Consumed at the next thread_switched_out for that specific thread.
        # This is the highest-priority attribution path (no SMP race condition).
        self._tid_pending: Dict[int, str] = {}   # tid → pending blocking cause

        # ── Retroactive correction: implicit blocking detection ────────────────
        # Tracks threads whose last segment is a tentative STATE_READY segment
        # (opened by thread_switched_out with no blocking event in the window).
        # If thread_sched_ready fires for a tentative tid before its next
        # thread_switched_in, the segment is retroactively corrected to
        # STATE_PENDING (implicit_block).
        self._tentative_tids: Set[int] = set()

        # Output structures
        self.timelines:  Dict[int, List[StateSegment]] = {}  # tid → segments
        self.audit_log:  List[Transition]              = []  # chronological log

    # ── Backward-compat property ───────────────────────────────────────────────

    @property
    def pending_blocking_event(self) -> Optional[str]:
        """Backward-compatible accessor for the last unmatched blocking event.

        Returns _last_blocking_ev.  External code and tests that reference
        sm.pending_blocking_event continue to work without modification.
        """
        return self._last_blocking_ev

    # ── Public API ─────────────────────────────────────────────────────────────

    def process_line(self, line: str, first_ts_ns: int) -> None:
        """
        Parse one CTF log line and apply state transition rules.

        Args:
            line:        Raw text line from the trace file.
            first_ts_ns: Absolute timestamp of the first event in nanoseconds.
                         Used to compute relative timestamps.
        """
        m = _LINE_RE.match(line.strip())
        if not m:
            return

        ts_ns    = _parse_ts_ns(m.group(1))
        rel_ts   = (ts_ns - first_ts_ns) / 1e9
        event    = m.group(2)
        args     = _parse_args(m.group(3) or '')

        self._handle_event(rel_ts, event, args)

    def ready_wait_time(self, tid: int) -> float:
        """Return total cumulative duration (seconds) spent in READY for tid."""
        return sum(
            (s.end_ts or 0.0) - s.start_ts
            for s in self.timelines.get(tid, [])
            if s.state == STATE_READY and s.end_ts is not None
        )

    def ranked_threads(self) -> List[dict]:
        """
        Return all threads sorted descending by cumulative READY wait time.

        Each entry: {'tid': int, 'name': str, 'ready_time': float}
        Pre-computed in the background worker before emitting to the ViewModel.
        """
        result = []
        for tid in self.timelines:
            result.append({
                'tid':        tid,
                'name':       self.thread_names.get(tid, f'thread_0x{tid:08x}'),
                'ready_time': self.ready_wait_time(tid),
            })
        result.sort(key=lambda x: -x['ready_time'])
        return result

    # ── Internal event dispatch ────────────────────────────────────────────────

    def _handle_event(self, rel_ts: float, event: str, args: dict) -> None:
        """Apply state transition rules for one parsed event."""

        # ── Rule 0a: thread_sched_pend — explicit thread_id blocking ──────────
        # thread_sched_pend carries the exact thread_id of the thread being
        # pended.  Store the cause in _tid_pending[tid] for consumption at
        # the next thread_switched_out for that thread.
        # This is the highest-priority attribution path.
        if event == 'thread_sched_pend':
            raw_tid = args.get('thread_id') or args.get('tid')
            if raw_tid is not None:
                tid  = int(raw_tid) & 0xFFFFFFFF
                name = args.get('name') or self.thread_names.get(tid, f'thread_0x{tid:08x}')
                self.thread_names[tid] = name
                # Use the last blocking event as the cause if available,
                # otherwise fall back to 'thread_sched_pend'.
                cause = self._last_blocking_ev or 'thread_sched_pend'
                self._tid_pending[tid] = cause
                self._last_blocking_ev = None   # consumed by explicit tid
            return

        # ── Rule 0b: Timestamp-proximity blocking events (no thread_id) ───────
        # Store the event name and timestamp.  Consumed by the next
        # thread_switched_out within _BLOCKING_WINDOW_S.
        if event in BLOCKING_EVENTS:
            self._last_blocking_ev = event
            self._last_blocking_ts = rel_ts
            return

        # ── Extract thread identity ────────────────────────────────────────────
        raw_tid = args.get('thread_id') or args.get('tid')
        if raw_tid is None:
            return

        tid  = int(raw_tid) & 0xFFFFFFFF
        name = args.get('name') or self.thread_names.get(tid, f'thread_0x{tid:08x}')
        self.thread_names[tid] = name
        self.last_event[tid]   = event

        # ── Rule 1: thread_sched_ready → READY (with retroactive correction) ──
        if event == 'thread_sched_ready':
            if tid in self._tentative_tids:
                # Retroactive correction: the tentative READY segment proves
                # the thread was actually blocked (it was removed from the
                # ready queue and is now being re-added).
                self._retroactive_correct(rel_ts, tid, name)
            else:
                # Normal wake-up from an explicit block (SLEEPING/PENDING).
                self._transition(rel_ts, tid, name, STATE_READY, event)

        # ── Rule 2: thread_switched_in → RUNNING ──────────────────────────────
        elif event == 'thread_switched_in':
            # Confirm any tentative READY segment — the thread ran without
            # being woken up, so it was genuinely preempted (not blocked).
            self._tentative_tids.discard(tid)
            self._transition(rel_ts, tid, name, STATE_RUNNING, event)

        # ── Rule 3: thread_switched_out → SLEEPING / PENDING / tentative READY
        elif event == 'thread_switched_out':
            # Priority 1: explicit per-thread pending (from thread_sched_pend)
            if tid in self._tid_pending:
                cause     = self._tid_pending.pop(tid)
                new_state = BLOCKING_EVENT_STATE.get(cause, STATE_PENDING)
                self._transition(rel_ts, tid, name, new_state, cause)

            # Priority 2: timestamp-proximity blocking event
            elif (self._last_blocking_ev is not None and
                  rel_ts - self._last_blocking_ts <= _BLOCKING_WINDOW_S):
                cause     = self._last_blocking_ev
                new_state = BLOCKING_EVENT_STATE.get(cause, STATE_SLEEPING)
                self._last_blocking_ev = None   # consumed
                self._transition(rel_ts, tid, name, new_state, cause)

            # Priority 3: tentative READY (may be retroactively corrected)
            else:
                self._tentative_transition(rel_ts, tid, name)

        # ── Rule 4: thread_suspend → SUSPENDED ────────────────────────────────
        elif event == 'thread_suspend':
            self._tentative_tids.discard(tid)
            self._transition(rel_ts, tid, name, STATE_SUSPENDED, event)

        # ── Rule 5: thread_resume → READY ─────────────────────────────────────
        elif event == 'thread_resume':
            self._transition(rel_ts, tid, name, STATE_READY, event)

        # ── Rule 6: thread_abort → DEAD ───────────────────────────────────────
        elif event == 'thread_abort':
            self._tentative_tids.discard(tid)
            self._transition(rel_ts, tid, name, STATE_DEAD, event)

    # ── Segment management ─────────────────────────────────────────────────────

    def _transition(
        self,
        rel_ts:    float,
        tid:       int,
        name:      str,
        new_state: int,
        cause:     str,
    ) -> None:
        """
        Apply a state transition for tid at rel_ts.

        Invariants enforced:
          - No-op if the thread is already in new_state.
          - Previous segment is closed at rel_ts before the new one opens.
          - Segments are strictly non-overlapping.
        """
        prev_state_num  = self.states.get(tid, -1)
        if prev_state_num == new_state:
            return  # No change → skip

        prev_state_name = STATE_NAMES.get(prev_state_num, 'UNKNOWN')
        new_state_name  = STATE_NAMES[new_state]

        # Close the previous open segment for this thread
        segs = self.timelines.setdefault(tid, [])
        if segs and segs[-1].end_ts is None:
            segs[-1].end_ts = rel_ts

        # Open a new non-overlapping segment
        segs.append(StateSegment(
            start_ts=rel_ts,
            end_ts=None,
            state=new_state,
            cause=cause,
            tentative=False,
        ))

        # Update current state
        self.states[tid] = new_state

        # Append to chronological audit log
        self.audit_log.append(Transition(
            ts=rel_ts,
            thread_name=name,
            tid=tid,
            prev_state=prev_state_name,
            new_state=new_state_name,
            cause=cause,
        ))

    def _tentative_transition(
        self,
        rel_ts: float,
        tid:    int,
        name:   str,
    ) -> None:
        """
        Open a tentative STATE_READY segment that may be retroactively corrected.

        Called when thread_switched_out fires with no blocking event in the
        timestamp-proximity window.  The thread is tentatively assumed to have
        been preempted (STATE_READY), but if thread_sched_ready fires for it
        before the next thread_switched_in, the segment will be retroactively
        corrected to STATE_PENDING (implicit_block).
        """
        prev_state_num  = self.states.get(tid, -1)
        prev_state_name = STATE_NAMES.get(prev_state_num, 'UNKNOWN')

        # Close the previous open segment
        segs = self.timelines.setdefault(tid, [])
        if segs and segs[-1].end_ts is None:
            segs[-1].end_ts = rel_ts

        # Open a tentative READY segment
        segs.append(StateSegment(
            start_ts=rel_ts,
            end_ts=None,
            state=STATE_READY,
            cause='preempted',
            tentative=True,
        ))

        # Update current state
        self.states[tid] = STATE_READY

        # Mark as tentative
        self._tentative_tids.add(tid)

        # Append to audit log (may be superseded by retroactive correction)
        self.audit_log.append(Transition(
            ts=rel_ts,
            thread_name=name,
            tid=tid,
            prev_state=prev_state_name,
            new_state='READY',
            cause='preempted',
        ))

    def _retroactive_correct(
        self,
        rel_ts: float,
        tid:    int,
        name:   str,
    ) -> None:
        """
        Retroactively correct a tentative READY segment to STATE_PENDING.

        Called when thread_sched_ready fires for a thread that has a tentative
        READY segment.  The presence of thread_sched_ready proves the thread
        was removed from the ready queue (i.e., it was actually blocked), not
        just preempted.

        The correction:
          1. Rewrite the tentative segment: STATE_READY → STATE_PENDING,
             cause → 'implicit_block', close at rel_ts.
          2. Open a new STATE_READY segment at rel_ts (thread is now woken).
          3. Remove tid from _tentative_tids.
          4. Append a corrected Transition to the audit log.
        """
        segs = self.timelines.get(tid, [])
        if not segs:
            return

        last_seg = segs[-1]
        if last_seg.state != STATE_READY or not last_seg.tentative:
            # Not a tentative segment — fall through to normal READY transition
            self._transition(rel_ts, tid, name, STATE_READY, 'thread_sched_ready')
            return

        # ── Retroactively rewrite the tentative segment ────────────────────────
        last_seg.state     = STATE_PENDING
        last_seg.cause     = 'implicit_block'
        last_seg.tentative = False
        last_seg.end_ts    = rel_ts

        # ── Open a new READY segment (thread is now woken up) ─────────────────
        segs.append(StateSegment(
            start_ts=rel_ts,
            end_ts=None,
            state=STATE_READY,
            cause='thread_sched_ready',
            tentative=False,
        ))
        self.states[tid] = STATE_READY

        # ── Append corrected transition to audit log ───────────────────────────
        self.audit_log.append(Transition(
            ts=rel_ts,
            thread_name=name,
            tid=tid,
            prev_state='PENDING',
            new_state='READY',
            cause='thread_sched_ready (implicit_block corrected)',
        ))

        # ── Remove from tentative set ──────────────────────────────────────────
        self._tentative_tids.discard(tid)