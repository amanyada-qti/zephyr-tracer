# SPDX-License-Identifier: Apache-2.0

"""
@file timeline_viewmodel.py
@brief Reactive ViewModel for the CPU Timeline and CPU Load panels.

Manages the active viewport time window, visible thread set, selected segment,
flag markers, and range selection state.  All timeline canvas interactions
flow through this ViewModel before reaching the domain layer.

Visibility-aware: all signal handlers check isVisible() before performing work.
"""

from __future__ import annotations

from typing import Optional, Set

from PySide6.QtCore import QObject, Signal

from core.domain.models.trace import Segment, TraceData
from core.presentation.themes.dark_theme import (
    MIN_RANGE_S, PAN_FRACTION, ZOOM_IN_FACTOR, ZOOM_OUT_FACTOR,
)


class TimelineViewModel(QObject):
    """
    Manages viewport state for the CPU Timeline canvas.

    Signals:
        viewport_changed(t_start, t_end)  — visible time window changed.
        segment_selected(Segment)         — user clicked a segment.
        range_selected(t_start, t_end)    — two-click range measurement.
        visibility_changed()              — thread visibility set changed.
        flags_changed()                   — flag markers added/removed.
        trace_loaded()                    — new TraceData loaded.
    """

    viewport_changed   = Signal(float, float)
    segment_selected   = Signal(object)   # Segment | None
    range_selected     = Signal(float, float)
    visibility_changed = Signal()
    flags_changed      = Signal()
    trace_loaded       = Signal()
    flag_mode_changed  = Signal(bool)     # emitted when flag-mode toggle changes
    # Selection range signals — SSoT for start/end/preview flags
    selection_changed  = Signal(object, object)   # (start_t | None, end_t | None)
    preview_changed    = Signal(object)            # (preview_t | None)
    # Live-mode viewport signals
    follow_live_changed = Signal(bool)   # emitted when follow-live mode toggles
    live_paused_changed = Signal(bool)   # emitted when pause/inspect mode toggles

    def __init__(self, parent: Optional[QObject] = None) -> None:
        super().__init__(parent)
        self._trace_data:        Optional[TraceData] = None
        self._t_start:           float               = 0.0
        self._t_end:             float               = 1.0
        self._selected_segment:  Optional[Segment]   = None
        self._visible_threads:   Set[int]            = set()
        self._flags:             list                = []   # [float, ...]
        self._range_start:       Optional[float]     = None
        self._show_migrations:   bool                = False
        # ── Flag-mode interaction gate ────────────────────────────────────────
        # When True: hover tooltips, flag placement, and range selection are
        # active on the timeline canvas.  When False: all those interactions
        # are completely bypassed.  Managed by a single bool — no over-engineering.
        self._flag_mode_active:  bool                = False
        # ── Selection range SSoT ──────────────────────────────────────────────
        # These are the single source of truth for the selection range.
        # All section views read from here; no local copies exist.
        self._sel_start:   Optional[float] = None
        self._sel_end:     Optional[float] = None
        self._sel_preview: Optional[float] = None
        # ── Live-mode viewport state ──────────────────────────────────────────
        # follow_live: viewport auto-scrolls to the latest timestamp on each tick.
        # live_paused: viewport is frozen; events continue buffering in background.
        # When the user zooms/pans manually, follow_live is automatically disabled.
        self._follow_live: bool = False
        self._live_paused: bool = False

    # ── Trace loading ─────────────────────────────────────────────────────────

    def load_trace(self, trace_data: TraceData) -> None:
        self._trace_data      = trace_data
        self._t_start         = 0.0
        self._t_end           = trace_data.total_duration
        self._selected_segment = None
        self._visible_threads  = set(trace_data.thread_name_map.keys())
        self._flags            = []
        self._range_start      = None
        self.trace_loaded.emit()
        self.viewport_changed.emit(self._t_start, self._t_end)

    @property
    def trace_data(self) -> Optional[TraceData]:
        return self._trace_data

    # ── Viewport state ────────────────────────────────────────────────────────

    @property
    def t_start(self) -> float:
        return self._t_start

    @property
    def t_end(self) -> float:
        return self._t_end

    @property
    def t_range(self) -> float:
        return self._t_end - self._t_start

    def set_viewport(self, t_start: float, t_end: float) -> None:
        t_range = t_end - t_start
        if t_range < MIN_RANGE_S:
            return
        if self._trace_data:
            total = self._trace_data.total_duration
            if t_start < 0:
                t_end   = min(total, t_end - t_start)
                t_start = 0.0
            if t_end > total:
                t_start = max(0.0, t_start - (t_end - total))
                t_end   = total
        self._t_start = t_start
        self._t_end   = t_end
        # Manual zoom/pan disables Follow-Live.
        self.on_user_interaction()
        self.viewport_changed.emit(self._t_start, self._t_end)

    # ── Navigation ────────────────────────────────────────────────────────────

    def zoom_in(self) -> None:
        self._zoom(ZOOM_IN_FACTOR)

    def zoom_out(self) -> None:
        self._zoom(ZOOM_OUT_FACTOR)

    def zoom_at(self, t_cursor: float, factor: float) -> None:
        """Cursor-centered zoom."""
        half = self.t_range / (2.0 * factor)
        self.set_viewport(t_cursor - half, t_cursor + half)

    def pan_left(self) -> None:
        delta = self.t_range * PAN_FRACTION
        self.set_viewport(self._t_start - delta, self._t_end - delta)

    def pan_right(self) -> None:
        delta = self.t_range * PAN_FRACTION
        self.set_viewport(self._t_start + delta, self._t_end + delta)

    def fit(self) -> None:
        if self._trace_data:
            self.set_viewport(0.0, self._trace_data.total_duration)

    def jump_to_start(self) -> None:
        dur = self.t_range
        self.set_viewport(0.0, dur)

    def jump_to_end(self) -> None:
        if self._trace_data:
            total = self._trace_data.total_duration
            dur   = self.t_range
            self.set_viewport(total - dur, total)

    def _zoom(self, factor: float) -> None:
        mid   = (self._t_start + self._t_end) / 2.0
        half  = self.t_range / (2.0 * factor)
        self.set_viewport(mid - half, mid + half)

    # ── Segment selection ─────────────────────────────────────────────────────

    def select_segment(self, seg: Optional[Segment]) -> None:
        self._selected_segment = seg
        self.segment_selected.emit(seg)

    @property
    def selected_segment(self) -> Optional[Segment]:
        return self._selected_segment

    # ── Two-click range measurement ───────────────────────────────────────────

    def on_timeline_click(self, t: float) -> None:
        """Handle a single click on the timeline canvas."""
        if self._range_start is None:
            self._range_start = t
        else:
            t0 = min(self._range_start, t)
            t1 = max(self._range_start, t)
            self._range_start = None
            self.range_selected.emit(t0, t1)

    def clear_range(self) -> None:
        self._range_start = None

    # ── Thread visibility ─────────────────────────────────────────────────────

    @property
    def visible_threads(self) -> Set[int]:
        return self._visible_threads

    def set_thread_visible(self, thread_idx: int, visible: bool) -> None:
        if visible:
            self._visible_threads.add(thread_idx)
        else:
            self._visible_threads.discard(thread_idx)
        self.visibility_changed.emit()

    def set_all_threads_visible(self, visible: bool) -> None:
        if self._trace_data:
            if visible:
                self._visible_threads = set(self._trace_data.thread_name_map.keys())
            else:
                self._visible_threads = set()
            self.visibility_changed.emit()

    # ── Flag markers ──────────────────────────────────────────────────────────

    @property
    def flags(self) -> list:
        return list(self._flags)

    def add_flag(self, t: float) -> None:
        self._flags.append(t)
        self.flags_changed.emit()

    def remove_nearest_flag(self, t: float, px_tolerance_s: float) -> None:
        if not self._flags:
            return
        nearest = min(self._flags, key=lambda f: abs(f - t))
        if abs(nearest - t) <= px_tolerance_s:
            self._flags.remove(nearest)
            self.flags_changed.emit()

    # ── Migration markers ─────────────────────────────────────────────────────

    @property
    def show_migrations(self) -> bool:
        return self._show_migrations

    def set_show_migrations(self, show: bool) -> None:
        self._show_migrations = show
        self.visibility_changed.emit()

    # ── Selection range (SSoT) ────────────────────────────────────────────────

    @property
    def sel_start(self) -> Optional[float]:
        return self._sel_start

    @property
    def sel_end(self) -> Optional[float]:
        return self._sel_end

    @property
    def sel_preview(self) -> Optional[float]:
        return self._sel_preview

    def set_selection(self, start_t: Optional[float],
                      end_t: Optional[float]) -> None:
        """Update selection range and clear preview.  Called by any section view click."""
        self._sel_start   = start_t
        self._sel_end     = end_t
        self._sel_preview = None
        self.selection_changed.emit(start_t, end_t)
        self.preview_changed.emit(None)

    def set_preview(self, t: Optional[float]) -> None:
        """Update hover preview line.  Called by mouseMoveEvent when flag_mode_active."""
        self._sel_preview = t
        self.preview_changed.emit(t)

    def clear_selection(self) -> None:
        """Clear selection range and preview (toolbar Clear Flags / Clear Selection action)."""
        self._sel_start   = None
        self._sel_end     = None
        self._sel_preview = None
        self.selection_changed.emit(None, None)
        self.preview_changed.emit(None)

    # ── Flag-mode interaction gate ────────────────────────────────────────────

    @property
    def flag_mode_active(self) -> bool:
        """
        Global interaction gate for flag placement and range selection.

        When True:  hover tooltips, flag placement, and range selection
                    are active on the timeline canvas.
        When False: all those interactions are completely bypassed.
        """
        return self._flag_mode_active

    def set_flag_mode_active(self, active: bool) -> None:
        """Called by the Toolbar toggle action (toggled signal)."""
        if self._flag_mode_active == active:
            return
        self._flag_mode_active = active
        self.flag_mode_changed.emit(active)

    # ── Live-mode viewport control ────────────────────────────────────────────

    @property
    def follow_live(self) -> bool:
        """
        When True, the viewport auto-scrolls to the latest timestamp on each
        incremental update from LiveProvider.
        """
        return self._follow_live

    @property
    def live_paused(self) -> bool:
        """
        When True, the viewport is frozen in Pause/Inspect mode.
        Events continue buffering in the background; resuming instantly
        snaps the view to the latest timestamp.
        """
        return self._live_paused

    def set_follow_live(self, active: bool) -> None:
        """
        Enable or disable Follow-Live auto-scroll mode.

        Called by the 'Follow Live' toolbar button in live/main.py.
        When enabled, any manual zoom/pan will automatically disable it.
        """
        if self._follow_live == active:
            return
        self._follow_live = active
        if active:
            self._live_paused = False
            self.live_paused_changed.emit(False)
        self.follow_live_changed.emit(active)
        if active and self._trace_data is not None:
            self.advance_live_viewport(self._trace_data.total_duration)

    def set_live_paused(self, paused: bool) -> None:
        """
        Enter or exit Pause/Inspect mode.

        Called by the 'Pause' toolbar button in live/main.py.
        When paused, the viewport is frozen but events continue buffering.
        Unpausing resumes Follow-Live.
        """
        if self._live_paused == paused:
            return
        self._live_paused = paused
        if paused and self._follow_live:
            self._follow_live = False
            self.follow_live_changed.emit(False)
        self.live_paused_changed.emit(paused)
        if not paused:
            self.set_follow_live(True)

    def advance_live_viewport(self, max_ts: float) -> None:
        """
        Advance the viewport to the latest timestamp if Follow-Live is active.

        Called by MainWindow._on_provider_incremental_update on every tick.
        Preserves the current viewport width (zoom level) and slides the
        window forward so t_end == max_ts.

        If the user has manually zoomed/panned (follow_live is False) or
        has entered Pause/Inspect mode (live_paused is True), this is a no-op.
        """
        if not self._follow_live or self._live_paused:
            return
        if max_ts <= 0:
            return
        current_width = max(self.t_range, 1.0)
        new_t_end   = max_ts
        new_t_start = max(0.0, new_t_end - current_width)
        # Only emit if the viewport actually moved
        if abs(new_t_end - self._t_end) > 1e-6:
            self._t_start = new_t_start
            self._t_end   = new_t_end
            self.viewport_changed.emit(self._t_start, self._t_end)

    def update_live_trace(self, trace_data: TraceData) -> None:
        """
        Update trace data for live mode without resetting the viewport.

        Unlike :meth:`load_trace`, this method:
          - Does NOT reset the viewport to [0, total_duration].
          - Does NOT clear flags or selection state.
          - Adds any new threads to the visible set (never removes existing ones).
          - Advances the viewport if follow_live is active.

        Called by MainWindow._on_provider_incremental_update on every tick.
        """
        self._trace_data = trace_data
        # Merge any new threads into the visible set
        self._visible_threads |= set(trace_data.thread_name_map.keys())
        self.trace_loaded.emit()
        # Advance viewport if follow_live is active
        self.advance_live_viewport(trace_data.total_duration)

    def on_user_interaction(self) -> None:
        """
        Called when the user manually zooms or pans the timeline.

        Automatically disables Follow-Live mode so the viewport stays
        at the user's chosen position instead of jumping to the latest data.
        """
        if self._follow_live:
            self._follow_live = False
            self.follow_live_changed.emit(False)
