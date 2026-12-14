# SPDX-License-Identifier: Apache-2.0

"""
@file thread_legend.py
@brief Thread Representation panel — color legend with visibility checkboxes.

Displays all threads with their assigned colors and checkboxes to toggle
visibility on the CPU timeline.  Propagates visibility changes to the
TimelineViewModel.
"""

from __future__ import annotations

from typing import Dict, Optional

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QCheckBox, QHBoxLayout, QLabel, QScrollArea,
    QSizePolicy, QVBoxLayout, QWidget,
)

from core.domain.models.trace import TraceData
from core.presentation.themes.dark_theme import (
    BG_PANEL, DIM_COLOR, GOLD, SEP_COLOR, TEXT_COLOR, thread_color,
)
from core.presentation.viewmodels.timeline_viewmodel import TimelineViewModel


class _ColorSwatch(QWidget):
    """A small colored rectangle used as a thread color indicator."""

    def __init__(self, color: str, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self._color = color
        self.setFixedSize(14, 14)

    def paintEvent(self, event) -> None:
        from PySide6.QtGui import QPainter
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        p.fillRect(self.rect(), QColor(self._color))


class ThreadLegendPanel(QWidget):
    """
    Thread Representation panel.

    Shows a scrollable list of thread name + color swatch + visibility checkbox.
    Emits visibility_changed(thread_idx, visible) when a checkbox is toggled.
    """

    PANEL_ID = 'panel.thread_legend'

    visibility_changed = Signal(int, bool)

    def __init__(
        self,
        vm:     TimelineViewModel,
        parent: Optional[QWidget] = None,
    ) -> None:
        super().__init__(parent)
        self._vm = vm
        self._checkboxes: Dict[int, QCheckBox] = {}

        self.setStyleSheet(f'background: {BG_PANEL};')

        # Scrollable container
        self._container = QWidget()
        self._container.setStyleSheet(f'background: {BG_PANEL};')
        self._vbox = QVBoxLayout(self._container)
        self._vbox.setContentsMargins(6, 6, 6, 6)
        self._vbox.setSpacing(3)
        self._vbox.addStretch()

        scroll = QScrollArea(self)
        scroll.setWidget(self._container)
        scroll.setWidgetResizable(True)
        scroll.setStyleSheet(
            f'QScrollArea {{ border: none; background: {BG_PANEL}; }}'
        )

        # Select All / Clear All controls
        ctrl_row = QWidget()
        ctrl_row.setStyleSheet(f'background: {BG_PANEL};')
        ctrl_layout = QHBoxLayout(ctrl_row)
        ctrl_layout.setContentsMargins(6, 4, 6, 4)

        btn_all = QLabel('<a href="#all" style="color: #58a6ff;">All</a>')
        btn_all.setTextInteractionFlags(Qt.LinksAccessibleByMouse)
        btn_all.linkActivated.connect(lambda _: self._set_all(True))

        btn_none = QLabel('<a href="#none" style="color: #58a6ff;">None</a>')
        btn_none.setTextInteractionFlags(Qt.LinksAccessibleByMouse)
        btn_none.linkActivated.connect(lambda _: self._set_all(False))

        ctrl_layout.addWidget(QLabel(
            'Threads',
            styleSheet=f'color: {GOLD}; font-weight: bold; font-size: 9pt;',
        ))
        ctrl_layout.addStretch()
        ctrl_layout.addWidget(btn_all)
        ctrl_layout.addWidget(QLabel('|', styleSheet=f'color: {DIM_COLOR};'))
        ctrl_layout.addWidget(btn_none)

        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)
        outer.addWidget(ctrl_row)
        outer.addWidget(scroll)

    # ── Data loading ──────────────────────────────────────────────────────────

    def load_trace(self, trace_data: TraceData) -> None:
        """Rebuild the legend from the new trace's thread name map."""
        self._clear_legend()
        for tidx in sorted(trace_data.thread_name_map.keys()):
            name  = trace_data.thread_name_map[tidx]
            color = thread_color(tidx)
            self._add_row(tidx, name, color)

    def update_live_trace(self, trace_data: TraceData) -> None:
        """
        Incrementally refresh the legend on a live-mode tick.

        Unlike load_trace(), existing rows and their checkbox state
        (visible/hidden) are preserved — only newly-discovered threads are
        appended as new rows.  Called on every LiveProvider tick so threads
        discovered after the first batch also appear in the legend.
        """
        for tidx in sorted(trace_data.thread_name_map.keys()):
            if tidx in self._checkboxes:
                continue
            name  = trace_data.thread_name_map[tidx]
            color = thread_color(tidx)
            self._add_row(tidx, name, color)

    def _clear_legend(self) -> None:
        self._checkboxes.clear()
        # Remove all items except the trailing stretch
        while self._vbox.count() > 1:
            item = self._vbox.takeAt(0)
            if item.widget():
                item.widget().deleteLater()

    def _add_row(self, tidx: int, name: str, color: str) -> None:
        row = QWidget()
        row.setStyleSheet(f'background: {BG_PANEL};')
        hl = QHBoxLayout(row)
        hl.setContentsMargins(2, 1, 2, 1)
        hl.setSpacing(6)

        swatch = _ColorSwatch(color, row)
        cb = QCheckBox(name, row)
        cb.setChecked(True)
        cb.setStyleSheet(
            f'QCheckBox {{ color: {TEXT_COLOR}; font-size: 8pt; '
            f'font-family: monospace; }}'
            f'QCheckBox::indicator {{ width: 12px; height: 12px; }}'
        )
        cb.toggled.connect(lambda checked, t=tidx: self._on_toggle(t, checked))

        hl.addWidget(swatch)
        hl.addWidget(cb)
        hl.addStretch()

        self._checkboxes[tidx] = cb
        # Insert before the trailing stretch
        self._vbox.insertWidget(self._vbox.count() - 1, row)

    # ── Checkbox interactions ─────────────────────────────────────────────────

    def _on_toggle(self, tidx: int, checked: bool) -> None:
        self._vm.set_thread_visible(tidx, checked)
        self.visibility_changed.emit(tidx, checked)

    def _set_all(self, visible: bool) -> None:
        for tidx, cb in self._checkboxes.items():
            cb.blockSignals(True)
            cb.setChecked(visible)
            cb.blockSignals(False)
        self._vm.set_all_threads_visible(visible)