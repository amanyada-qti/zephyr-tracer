# SPDX-License-Identifier: Apache-2.0

"""
@file thread_state_viewmodel.py
@brief Reactive ViewModel for the Thread State Timeline panel.

Responsibilities:
  1. Receive pre-sorted ranked thread list from ThreadStateWorker.
  2. Maintain a fixed 10-slot active lane list (active_slots).
  3. Expose swap_lane() for interactive per-slot thread replacement.
  4. Expose viewport state (t_start, t_end) for synchronized zoom/pan.
     (scale_x/offset_x are NOT stored here — the canvas computes them
     dynamically on every paintGL() call from its own widget width; see
     set_viewport() below.)
  5. Emit state_changed whenever the slot list or viewport changes.

Design:
  - active_slots is a list of exactly MAX_SLOTS TIDs.
  - Slot 0 is the topmost lane; slot 9 is the bottommost.
  - Swapping slot i with a new TID replaces only that lane.
  - all_threads_ranked is the full pre-sorted list from the background
    worker, used to populate the thread-picker combo box.
"""

from __future__ import annotations

from typing import List, Optional

from PySide6.QtCore import QObject, Signal

# Maximum number of simultaneously visible thread lanes
MAX_SLOTS: int = 10

# LOD threshold: if the visible time window exceeds this value (seconds),
# the canvas renders in Overview Mode (empty tracks, no state blocks).
# Below this threshold, full state blocks are rendered.
LOD_THRESHOLD_S: float = 0.100   # 100 milliseconds


class ThreadStateViewModel(QObject):
    """
    Manages the active lane slots and viewport state for the Thread State Canvas.

    Signals:
        state_changed:  Emitted when active_slots or viewport state changes.
                        The canvas connects to this to trigger a repaint.
    """

    state_changed = Signal()

    def __init__(self, sm, parent=None):
        """
        Args:
            sm: ThreadStateMachine instance (read-only access to timelines).
        """
        super().__init__(parent)
        self._sm = sm

        # Full ranked list received from the background worker.
        # Each entry: {'tid': int, 'name': str, 'ready_time': float}
        self.all_threads_ranked: List[dict] = []

        # Fixed 10-slot list of TIDs currently displayed as lanes.
        # Initialized to the Top-10 most-waited threads after parsing.
        self.active_slots: List[int] = []

        # Viewport state — stored as pure relative time bounds (seconds).
        # The canvas computes scale_x and offset_x dynamically on every
        # paintGL() call using its actual current widget width, making the
        # coordinate mapping immune to construction-time stale-width bugs
        # and window resize desynchronizations.
        self.t_start: float = 0.0
        self.t_end:   float = 1.0

    # ── Initialization ─────────────────────────────────────────────────────────

    def initialize_slots(self, ranked_threads: List[dict]) -> None:
        """
        Called once by the main thread when ThreadStateWorker emits finished().

        Populates all_threads_ranked and initializes active_slots to the
        Top-MAX_SLOTS most-waited threads.

        Args:
            ranked_threads: Pre-sorted list from ThreadStateMachine.ranked_threads().
        """
        self.all_threads_ranked = ranked_threads
        self.active_slots = [
            item['tid'] for item in ranked_threads[:MAX_SLOTS]
        ]
        self.state_changed.emit()

    # ── Slot management ────────────────────────────────────────────────────────

    def swap_lane(self, slot_idx: int, new_tid: int) -> None:
        """
        Replace the thread displayed in slot_idx with new_tid.

        Example:
            vm.swap_lane(0, tid_of_T13)
            → Slot 0 (previously T1) now shows T13's state lane.

        Args:
            slot_idx: 0-based index into active_slots (0 = topmost lane).
            new_tid:  TID of the thread to display in that slot.
        """
        if 0 <= slot_idx < len(self.active_slots):
            self.active_slots[slot_idx] = new_tid
            self.state_changed.emit()

    def thread_name(self, tid: int) -> str:
        """Return the display name for a TID, falling back to hex if unknown."""
        return self._sm.thread_names.get(tid, f'thread_0x{tid:08x}')

    def all_thread_names(self) -> List[tuple]:
        """
        Return a list of (tid, name, ready_time_s) for all parsed threads,
        sorted descending by ready_time.  Used to populate the thread-picker.
        """
        return [
            (item['tid'], item['name'], item['ready_time'])
            for item in self.all_threads_ranked
        ]

    # ── Active State Machine Property ─────────────────────────────────────────

    @property
    def sm(self):
        """
        Return the active, rebound ThreadStateMachine.

        This property is the canonical way for _LaneCanvas to access the
        state machine.  When MainWindow loads a new trace it rebinds
        self._sm on this ViewModel; the canvas reads it dynamically on
        every paintGL() call, so it always queries the correct instance.
        """
        return self._sm

    @sm.setter
    def sm(self, value) -> None:
        self._sm = value
        self.state_changed.emit()

    # ── Viewport synchronization ───────────────────────────────────────────────

    def set_viewport(self, t_start: float, t_end: float) -> None:
        """
        Update the visible time bounds.  Called by the main timeline canvas
        whenever the user zooms or pans, keeping all lanes synchronized.

        The canvas computes scale_x and offset_x dynamically on every
        paintGL() call using its actual current widget width, so this method
        only needs to store the pure time range.

        Args:
            t_start: Left edge of the visible window (relative seconds).
            t_end:   Right edge of the visible window (relative seconds).
        """
        self.t_start = t_start
        self.t_end   = t_end
        self.state_changed.emit()

    # ── LOD query ──────────────────────────────────────────────────────────────

    def is_overview_lod(self, canvas_width_px: int) -> bool:
        """
        Return True if the current viewport shows more than LOD_THRESHOLD_S
        seconds, meaning the canvas should render in Overview Mode (no blocks).

        Args:
            canvas_width_px: Width of the canvas widget in pixels (unused —
                             LOD is determined purely from the time range).
        """
        return (self.t_end - self.t_start) > LOD_THRESHOLD_S
