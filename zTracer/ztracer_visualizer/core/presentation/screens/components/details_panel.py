# SPDX-License-Identifier: Apache-2.0

"""
@file details_panel.py
@brief Selection Details panel — fetch-on-select thread and system metadata.

Displays contextual information for the currently selected timeline segment:
  - Thread level: utilization, migrations, priority, stack HWM, heap at ts.
  - System wide: CPU load, exec/total cycles, total migrations, trace metadata.

Visibility-aware: skips updates when hidden.
"""

from __future__ import annotations

from typing import Optional

from PySide6.QtWidgets import QLabel, QScrollArea, QVBoxLayout, QWidget

from core.domain.models.trace import Segment, TraceData
from core.presentation.themes.dark_theme import (
    BG_PANEL, DIM_COLOR, GOLD, GREEN_OK, RED_ERR, SEP_COLOR, TEXT_COLOR,
    fmt_bytes, fmt_time, thread_color,
)
from core.presentation.viewmodels.timeline_viewmodel import TimelineViewModel


def _lbl(text: str = '', color: str = TEXT_COLOR, bold: bool = False) -> QLabel:
    w = QLabel(text)
    w.setWordWrap(True)
    weight = 'bold' if bold else 'normal'
    w.setStyleSheet(
        f'color: {color}; font-size: 8pt; font-family: monospace; '
        f'font-weight: {weight}; background: transparent; padding: 1px 4px;'
    )
    return w


def _sep_line() -> QWidget:
    from PySide6.QtWidgets import QFrame
    line = QFrame()
    line.setFrameShape(QFrame.HLine)
    line.setStyleSheet(f'color: {SEP_COLOR};')
    line.setFixedHeight(1)
    return line


class DetailsPanel(QWidget):
    """
    Selection Details panel.

    Updated reactively when the TimelineViewModel emits segment_selected.
    Visibility-aware: skips all work when hidden.
    """

    PANEL_ID = 'panel.details'

    def __init__(
        self,
        vm:     TimelineViewModel,
        parent: Optional[QWidget] = None,
    ) -> None:
        super().__init__(parent)
        self._vm         = vm
        self._trace_data: Optional[TraceData] = None

        self.setStyleSheet(f'background: {BG_PANEL};')

        # Scrollable content area
        self._content = QWidget()
        self._content.setStyleSheet(f'background: {BG_PANEL};')
        self._vbox = QVBoxLayout(self._content)
        self._vbox.setContentsMargins(6, 6, 6, 6)
        self._vbox.setSpacing(2)

        self._placeholder = _lbl(
            'Click a segment to see details.',
            color=DIM_COLOR,
        )
        self._vbox.addWidget(self._placeholder)
        self._vbox.addStretch()

        scroll = QScrollArea(self)
        scroll.setWidget(self._content)
        scroll.setWidgetResizable(True)
        scroll.setStyleSheet(
            f'QScrollArea {{ border: none; background: {BG_PANEL}; }}'
        )

        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.addWidget(scroll)

        # Connect to ViewModel
        vm.segment_selected.connect(self._on_segment_selected)

    # ── Data loading ──────────────────────────────────────────────────────────

    def load_trace(self, trace_data: TraceData) -> None:
        self._trace_data = trace_data
        self._clear()

    def update_live_trace(self, trace_data: TraceData) -> None:
        """
        Refresh with a new live-mode TraceData snapshot without clearing the
        current selection.  Called on every LiveProvider tick so Util%,
        migrations, CPU load, exec/total cycles, and trace metadata stay
        current for the currently-selected segment.
        """
        self._trace_data = trace_data
        if not self.isVisible():
            return
        seg = self._vm.selected_segment
        if seg is not None:
            self._render(seg)

    # ── Signal handler ────────────────────────────────────────────────────────

    def _on_segment_selected(self, seg: Optional[Segment]) -> None:
        if not self.isVisible():
            return
        if seg is None or self._trace_data is None:
            self._clear()
            return
        self._render(seg)

    def showEvent(self, event) -> None:
        """Refresh when the Details tab becomes visible after being hidden."""
        super().showEvent(event)
        seg = self._vm.selected_segment
        if seg is not None and self._trace_data is not None:
            self._render(seg)
        else:
            self._clear()

    # ── Rendering ─────────────────────────────────────────────────────────────

    def _clear(self) -> None:
        self._placeholder.show()
        self._rebuild_content([self._placeholder])

    def _render(self, seg: Segment) -> None:
        # Explicitly hide the placeholder before building the detail view.
        # Simply removing it from the layout is not enough — Qt keeps the
        # widget visible at its last position until hide() is called.
        self._placeholder.hide()

        td    = self._trace_data
        tidx  = seg.thread_idx
        ts    = seg.start_time
        items = []

        # ── Thread Level ──────────────────────────────────────────────────────
        # Use the canonical thread_color() so the header matches the global
        # thread color used in the CPU Cores timeline and Thread Legend.
        t_color = thread_color(tidx)
        items.append(_lbl('Thread Level', color=t_color, bold=True))
        items.append(_lbl(f'Name       : {seg.label}', color=t_color, bold=True))
        items.append(_lbl(f'Index      : {tidx}'))
        items.append(_lbl(f'CPU        : {seg.core_id}'))
        items.append(_lbl(f'Duration   : {fmt_time(seg.duration)}'))

        util = td.thread_latest_util(tidx)
        if util is not None:
            items.append(_lbl(f'Util       : {util:.1f}%'))

        prio = td.thread_latest_prio(tidx)
        if prio is not None:
            items.append(_lbl(f'Priority   : {prio}'))

        mig_at = td.thread_migration_count_at_ts(tidx, ts)
        items.append(_lbl(f'Migrations : {mig_at}'))

        items.append(_sep_line())

        # ── System Wide ───────────────────────────────────────────────────────
        items.append(_lbl('System Wide', color=GOLD, bold=True))

        for cpu_id in range(td.n_cpus):
            load = td.cpu_avg_load(cpu_id)
            if load is not None:
                items.append(_lbl(f'CPU{cpu_id} load  : {load:.1f}%'))

        total_mig = td.thread_migration_count(tidx)
        items.append(_lbl(f'Total mig  : {total_mig}'))

        exec_d = td.cpu_exec_delta(seg.core_id)
        if exec_d is not None:
            items.append(_lbl(f'Exec cycles: {exec_d:,}'))

        total_d = td.cpu_total_delta(seg.core_id)
        if total_d is not None:
            items.append(_lbl(f'Total cyc  : {total_d:,}'))

        items.append(_sep_line())

        # ── Trace Metadata ────────────────────────────────────────────────────
        items.append(_lbl('Trace', color=GOLD, bold=True))
        items.append(_lbl(f'Duration   : {fmt_time(td.total_duration)}'))
        items.append(_lbl(f'Events     : {td.total_parsed_events():,}'))
        items.append(_lbl(f'Threads    : {len(td.thread_name_map)}'))

        items.append(_lbl(''))  # bottom padding
        self._rebuild_content(items)

    def _rebuild_content(self, items: list) -> None:
        """
        Replace the layout contents with `items`.

        The placeholder widget is never deleted — it is shown/hidden
        explicitly by _clear() and _render() before this method is called.
        All other widgets are deleted and recreated on each render.
        """
        while self._vbox.count():
            layout_item = self._vbox.takeAt(0)
            widget = layout_item.widget()
            if widget is None:
                continue
            if widget is self._placeholder:
                # Do not delete the reusable placeholder; visibility is
                # managed by _clear() / _render() before we get here.
                pass
            else:
                widget.deleteLater()
        for w in items:
            self._vbox.addWidget(w)
        self._vbox.addStretch()
