# SPDX-License-Identifier: Apache-2.0

"""
@file thread_state_machine.py
@brief Pure-domain thread state machine — zero UI dependencies.

Processes a stream of CTF trace events and maintains:
  - Per-thread current state (BLOCKED / READY / RUNNING)
  - Per-thread non-overlapping StateSegment history
  - Chronological global audit log of every transition

Key design decisions:
  1. pending_blocking_event register
     Events like k_sleep_enter carry no thread_id in the CTF log.
     They are captured in the register and consumed exactly once at
     the next thread_switched_out event.

  2. Non-overlapping segment invariant
     When a new segment opens, the previous segment for that thread is
     closed at the exact same timestamp.

  3. Zero UI dependencies
     This module imports only from core.domain.models.thread_state.
     It can be unit-tested without a Qt application context.
"""

from __future__ import annotations

import re
from typing import Dict, List, Optional

from ..models.thread_state import (
    STATE_BLOCKED, STATE_READY, STATE_RUNNING,
    STATE_NAMES, BLOCKING_EVENTS,
    StateSegment, Transition,
)

# ── CTF line regex ────────────────────────────────────────────────────────────
# Matches: [HH:MM:SS.nnnnnnnnn] (+delta) event_name: { ... }
_LINE_RE = re.compile(
    r'^\[(\d{2}:\d{2}:\d{2}\.\d+)\]\s+'   # group 1: absolute timestamp
    r'\([^)]+\)\s+'                         # delta (ignored)
    r'([a-zA-Z_][a-zA-Z0-9_]*)'            # group 2: event name
    r'(?::\s*\{([^}]*)\})?'                # group 3: optional args block
)

# Matches key=value pairs inside the args block
_KV_RE = re.compile(r'(\w+)\s*=\s*(?:"([^"]*)"|([\-\d]+))')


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


# ── ThreadStateMachine ────────────────────────────────────────────────────────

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

        # Pending register: captures thread-less blocking syscalls.
        # Consumed exactly once at the next thread_switched_out.
        self.pending_blocking_event: Optional[str] = None

        # Output structures
        self.timelines:  Dict[int, List[StateSegment]] = {}  # tid → segments
        self.audit_log:  List[Transition]              = []  # chronological log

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

        # ── Rule 0: Capture thread-less blocking syscalls ─────────────────────
        # These events carry no thread_id.  Store in the pending register;
        # it will be consumed at the next thread_switched_out.
        if event in BLOCKING_EVENTS:
            self.pending_blocking_event = event
            return

        # ── Extract thread identity ───────────────────────────────────────────
        raw_tid = args.get('thread_id') or args.get('tid')
        if raw_tid is None:
            return

        tid  = int(raw_tid) & 0xFFFFFFFF
        name = args.get('name') or self.thread_names.get(tid, f'thread_0x{tid:08x}')
        self.thread_names[tid] = name
        self.last_event[tid]   = event

        # ── Rule 1: thread_sched_ready → READY ───────────────────────────────
        if event == 'thread_sched_ready':
            self._transition(rel_ts, tid, name, STATE_READY, event)

        # ── Rule 2: thread_switched_in → RUNNING ─────────────────────────────
        elif event == 'thread_switched_in':
            self._transition(rel_ts, tid, name, STATE_RUNNING, event)

        # ── Rule 3: thread_switched_out → BLOCKED or READY ───────────────────
        elif event == 'thread_switched_out':
            if self.pending_blocking_event is not None:
                # Consume the pending blocking cause exactly once
                cause = self.pending_blocking_event
                self.pending_blocking_event = None          # ← cleared immediately
                self._transition(rel_ts, tid, name, STATE_BLOCKED, cause)
            else:
                self._transition(rel_ts, tid, name, STATE_READY, event)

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
            return  # No change — skip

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