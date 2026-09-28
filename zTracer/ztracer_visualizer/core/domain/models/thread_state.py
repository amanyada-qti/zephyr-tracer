# SPDX-License-Identifier: Apache-2.0

"""
@file thread_state.py
@brief Domain models for per-thread state tracking.

Defines the canonical state constants, StateSegment (non-overlapping time
intervals), and Transition (audit-log entries) used by ThreadStateMachine
and consumed by the presentation layer.

No UI framework dependencies — pure Python dataclasses only.

State hierarchy
───────────────
  STATE_BLOCKED   (0) — Generic blocked (backward compat / unknown cause)
  STATE_READY     (1) — In the scheduler run queue, waiting for a CPU
  STATE_RUNNING   (2) — Executing on a CPU core
  STATE_SLEEPING  (3) — Blocked on a timeout (k_sleep / k_busy_wait)
  STATE_PENDING   (4) — Blocked on a synchronization object (sem/mutex/msgq)
  STATE_SUSPENDED (5) — Explicitly suspended via k_thread_suspend()
  STATE_DEAD      (6) — Terminated via k_thread_abort() or natural exit

Backward compatibility
──────────────────────
  STATE_BLOCKED is kept as the generic fallback for traces captured without
  CONFIG_TRACING_MUTEX / CONFIG_TRACING_SEMAPHORE, or when the retroactive
  correction algorithm cannot determine the exact blocking cause.
  New code should prefer STATE_SLEEPING or STATE_PENDING where the cause
  is known.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Optional

# ── State constants ───────────────────────────────────────────────────────────
# Stored as uint8 in NumPy arrays for memory efficiency.

STATE_BLOCKED:   int = 0   # Generic blocked (backward compat / unknown cause)
STATE_READY:     int = 1   # In the scheduler run queue
STATE_RUNNING:   int = 2   # Executing on a CPU core
STATE_SLEEPING:  int = 3   # Blocked on a timeout (k_sleep)
STATE_PENDING:   int = 4   # Blocked on a sync object (sem/mutex/msgq)
STATE_SUSPENDED: int = 5   # k_thread_suspend() called
STATE_DEAD:      int = 6   # k_thread_abort() / natural exit

STATE_NAMES: dict[int, str] = {
    STATE_BLOCKED:   'BLOCKED',
    STATE_READY:     'READY',
    STATE_RUNNING:   'RUNNING',
    STATE_SLEEPING:  'SLEEPING',
    STATE_PENDING:   'PENDING',
    STATE_SUSPENDED: 'SUSPENDED',
    STATE_DEAD:      'DEAD',
}

# Events that indicate a thread is about to block on the next switch-out.
# These events carry no thread_id in the CTF log, so they are matched to
# the next thread_switched_out via timestamp proximity.
#
# Note: thread_sched_pend is NOT listed here because it carries an explicit
# thread_id and is handled directly in ThreadStateMachine._handle_event().
BLOCKING_EVENTS: frozenset[str] = frozenset({
    'mutex_lock_blocking',
    'semaphore_take_blocking',
    'k_sleep_enter',
})

# Mapping from blocking event name to the resulting state
BLOCKING_EVENT_STATE: dict[str, int] = {
    'k_sleep_enter':            STATE_SLEEPING,
    'mutex_lock_blocking':      STATE_PENDING,
    'semaphore_take_blocking':  STATE_PENDING,
    'thread_sched_pend':        STATE_PENDING,
}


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

    tentative
    ─────────
    When True, this segment was opened by a thread_switched_out event with
    no preceding explicit blocking event.  The state is tentatively set to
    STATE_READY (preempted heuristic).

    If a thread_sched_ready event is later observed for this thread before
    its next thread_switched_in, the segment is retroactively corrected to
    STATE_PENDING (implicit_block) — proving the thread was removed from the
    ready queue and was actually blocked.

    If thread_switched_in fires without any intermediate thread_sched_ready,
    the tentative flag is cleared and the segment remains STATE_READY
    (preemption confirmed).
    """
    start_ts:  float
    end_ts:    Optional[float]   # None = still active
    state:     int               # STATE_* constant
    cause:     str               # Trigger event name (e.g. 'k_sleep_enter')
    tentative: bool = field(default=False)  # May be retroactively corrected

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
        prev_state='RUNNING'  new_state='SLEEPING'  cause='k_sleep_enter'
    """
    ts:          float
    thread_name: str
    tid:         int
    prev_state:  str   # 'UNKNOWN' if first transition for this thread
    new_state:   str
    cause:       str