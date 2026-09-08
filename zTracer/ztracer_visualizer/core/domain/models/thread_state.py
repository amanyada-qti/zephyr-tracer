# SPDX-License-Identifier: Apache-2.0

"""
@file thread_state.py
@brief Domain models for per-thread state tracking.

Defines the canonical state constants, StateSegment (non-overlapping time
intervals), and Transition (audit-log entries) used by ThreadStateMachine
and consumed by the presentation layer.

No UI framework dependencies — pure Python dataclasses only.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Optional

# ── State constants ───────────────────────────────────────────────────────────
# Stored as uint8 in NumPy arrays for memory efficiency.

STATE_BLOCKED: int = 0
STATE_READY:   int = 1
STATE_RUNNING: int = 2

STATE_NAMES: dict[int, str] = {
    STATE_BLOCKED: 'BLOCKED',
    STATE_READY:   'READY',
    STATE_RUNNING: 'RUNNING',
}

# Events that indicate a thread is about to block on the next switch-out.
# These events carry no thread_id in the CTF log, so they are captured in
# the ThreadStateMachine.pending_blocking_event register and consumed once
# at the next thread_switched_out event.
BLOCKING_EVENTS: frozenset[str] = frozenset({
    'mutex_lock_blocking',
    'semaphore_take_blocking',
    'thread_sched_pend',
    'k_sleep_enter',
})


# ── Domain dataclasses ────────────────────────────────────────────────────────

@dataclass
class StateSegment:
    """
    A single non-overlapping time interval for one thread in one state.

    Invariant: for any thread, consecutive segments satisfy
        segments[i].end_ts == segments[i+1].start_ts
    The last segment has end_ts = None (still active at trace end).

    Timestamps are stored as relative seconds:
        rel_ts = (abs_ts_ns - first_ts_ns) / 1e9
    """
    start_ts: float
    end_ts:   Optional[float]   # None = still active
    state:    int               # STATE_BLOCKED | STATE_READY | STATE_RUNNING
    cause:    str               # Trigger event name (e.g. 'k_sleep_enter')

    @property
    def duration(self) -> Optional[float]:
        """Duration in seconds, or None if the segment is still open."""
        if self.end_ts is None:
            return None
        return self.end_ts - self.start_ts

    @property
    def state_name(self) -> str:
        return STATE_NAMES.get(self.state, 'UNKNOWN')


@dataclass
class Transition:
    """
    A single state-change event in the chronological audit log.

    Example row:
        ts=0.009213  thread_name='cam_encoder'  tid=1073927120
        prev_state='RUNNING'  new_state='BLOCKED'  cause='k_sleep_enter'
    """
    ts:          float
    thread_name: str
    tid:         int
    prev_state:  str   # 'UNKNOWN' if first transition for this thread
    new_state:   str
    cause:       str