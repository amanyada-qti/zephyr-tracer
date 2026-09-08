# SPDX-License-Identifier: Apache-2.0

"""
@file memory_dashboard.py
@brief Memory Utilization Dashboard — full port of the legacy memory_widget.py.

Provides 100% visual and functional parity with the legacy ztracer_visualizer
Memory Dashboard, including:
  - Per-thread stack usage chart with Top-N filter, search, and checkboxes.
  - Per-thread heap usage chart (outstanding bytes, HWM) with Top-N filter.
  - Memory Slab chart (Used / Free / Max blocks).
  - Dynamic RAM % chart (Heap + Slab combined).
  - System Overview panel with bright, spacious, readable text.

Adapted from:
  zTracer/ztracer_visualizer/post_process/qt_viewer/memory_widget.py
  (class MemoryWidget → renamed MemoryDashboard for clean-architecture compatibility)
"""

from __future__ import annotations

from collections import defaultdict
from typing import Callable, Optional

from PySide6.QtCore import Qt, QPointF, Signal
from PySide6.QtGui import (
    QBrush, QColor, QFont, QFontMetrics, QPainter, QPen, QPolygonF,
)
from PySide6.QtWidgets import (
    QCheckBox, QComboBox, QFrame, QGridLayout, QHBoxLayout, QLabel,
    QLineEdit, QScrollArea, QSizePolicy, QSplitter, QVBoxLayout, QWidget,
)

from core.domain.models.trace import TraceData
from core.presentation.themes.dark_theme import (
    BG_DARK, BG_HEADER, BG_PANEL, SEP_COLOR, TEXT_COLOR, DIM_COLOR,
    GOLD, thread_color, CPU_COLORS, fmt_time,
)

# ── Colour palette ─────────────────────────────────────────────────────────
_HEAP_ALLOC  = '#58a6ff'
_HEAP_FREE   = '#3fb950'
_HEAP_HWM    = '#f85149'
_SLAB_USED   = '#bc8cff'
_SLAB_FREE   = '#3fb950'
_SLAB_MAX    = '#f85149'
_STACK_TOTAL = '#e3b341'
_PHYS_USED   = '#58a6ff'
_PHYS_FREE   = '#3fb950'
_ROM_USED    = '#f0883e'
_DYN_USED    = '#58a6ff'
_DYN_AVAIL   = '#3fb950'
_MAP_KERNEL  = '#484f58'
_MAP_STACK   = '#e3b341'
_MAP_HEAP_U  = '#58a6ff'
_MAP_HEAP_F  = '#1a3a5c'
_MAP_SLAB_U  = '#bc8cff'
_MAP_SLAB_F  = '#3a1f5c'
_MAP_GUARD   = '#f85149'
_MAP_FREE    = '#21262d'
_ROM_BAR_USED = '#f0883e'
_ROM_BAR_FREE = '#1a2a1a'
_AXIS_CLR    = '#8b949e'
_SLAB_BLK_SZ = 64
_INFO_TEXT   = '#e6edf3'
_STAT_TEXT   = '#ffffff'


# ── Formatters ──────────────────────────────────────────────────────────────
def _fmt_bytes(b: int) -> str:
    if b >= 1024 * 1024: return f'{b / 1024 / 1024:.1f}M'
    if b >= 1024: return f'{b / 1024:.1f}K'
    return f'{b}B'


def _fmt_blocks(n: int) -> str: return str(n)
def _fmt_pct(v: int) -> str: return f'{v}%'


# ── Helpers ─────────────────────────────────────────────────────────────────
def _sep() -> QFrame:
    line = QFrame()
    line.setFrameShape(QFrame.HLine)
    line.setStyleSheet(f'color: {SEP_COLOR};')
    line.setFixedHeight(1)
    return line


def _lbl(text: str = '', color: str = None, bold: bool = False, size: int = 8) -> QLabel:
    lbl = QLabel(text)
    lbl.setWordWrap(True)
    c = color or _INFO_TEXT
    w = 'bold' if bold else 'normal'
    lbl.setStyleSheet(
        f'color: {c}; font-size: {size}pt; font-family: monospace; '
        f'font-weight: {w}; border: none; padding: 2px 4px;')
    return lbl


def _scroll_wrap(widget: QWidget) -> QScrollArea:
    sa = QScrollArea()
    sa.setWidget(widget)
    sa.setWidgetResizable(True)
    sa.setStyleSheet(
        'QScrollArea { border: 2px solid #ffffff; border-radius: 4px;'
        f' background: {BG_PANEL}; }}'
        f'QScrollBar:vertical {{ background: {BG_DARK}; width: 8px; margin: 0; }}'
        'QScrollBar::handle:vertical { background: #555; border-radius: 4px; min-height: 20px; }'
        'QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical { height: 0; }'
        f'QScrollBar:horizontal {{ background: {BG_DARK}; height: 8px; margin: 0; }}'
        'QScrollBar::handle:horizontal { background: #555; border-radius: 4px; min-width: 20px; }'
        'QScrollBar::add-line:horizontal, QScrollBar::sub-line:horizontal { width: 0; }'
    )
    return sa


def _interpolate(pts: list, t: float) -> Optional[float]:
    if not pts: return None
    if t <= pts[0][0]: return float(pts[0][1])
    if t >= pts[-1][0]: return float(pts[-1][1])
    for i in range(len(pts) - 1):
        t0, v0 = pts[i]; t1, v1 = pts[i + 1]
        if t0 <= t <= t1:
            return float(v0) if t1 == t0 else float(v0) + (t - t0) / (t1 - t0) * float(v1 - v0)
    return float(pts[-1][1])


# ── Vertical scrollable legend ───────────────────────────────────────────────
class _VertLegend(QWidget):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setFixedWidth(148)
        self.setStyleSheet(f'background: {BG_DARK}; border: none;')
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)
        self._scroll = QScrollArea()
        self._scroll.setWidgetResizable(True)
        self._scroll.setStyleSheet(
            f'QScrollArea {{ border: none; background: {BG_DARK}; }}'
            f'QScrollBar:vertical {{ background: {BG_DARK}; width: 6px; }}'
            'QScrollBar::handle:vertical { background: #555; border-radius: 3px; }'
            'QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical { height: 0; }'
        )
        self._container = QWidget()
        self._container.setStyleSheet(f'background: {BG_DARK};')
        self._layout = QVBoxLayout(self._container)
        self._layout.setContentsMargins(4, 4, 4, 4)
        self._layout.setSpacing(3)
        self._layout.addStretch()
        self._scroll.setWidget(self._container)
        outer.addWidget(self._scroll)

    def set_items(self, items: list) -> None:
        while self._layout.count() > 1:
            item = self._layout.takeAt(0)
            if item.widget():
                item.widget().deleteLater()
        for color, label in items:
            row = QWidget()
            row.setStyleSheet(f'background: {BG_DARK}; border: none;')
            rl = QHBoxLayout(row)
            rl.setContentsMargins(2, 1, 2, 1)
            rl.setSpacing(5)
            sw = QLabel()
            sw.setFixedSize(10, 10)
            sw.setStyleSheet(f'background: {color}; border-radius: 2px;')
            rl.addWidget(sw)
            lbl = QLabel(label)
            lbl.setStyleSheet(
                f'color: {_INFO_TEXT}; font-size: 7pt; font-family: monospace; border: none;')
            lbl.setWordWrap(False)
            rl.addWidget(lbl)
            rl.addStretch()
            self._layout.insertWidget(self._layout.count() - 1, row)


# ── Thread selector with checkboxes ─────────────────────────────────────────
class _StackThreadSelector(QWidget):
    selection_changed = Signal()

    def __init__(self, title: str = 'Visible stack lines', parent=None):
        super().__init__(parent)
        self.setFixedWidth(190)
        self.setStyleSheet(f'background: {BG_DARK}; border: none;')
        self._rows: dict = {}
        self._updating = False

        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(3)

        title_lbl = QLabel(title)
        title_lbl.setStyleSheet(
            f'color: {GOLD}; font-weight: bold; font-size: 7pt; '
            f'font-family: monospace; background: {BG_DARK}; border: none;')
        outer.addWidget(title_lbl)

        self._scroll = QScrollArea()
        self._scroll.setWidgetResizable(True)
        self._scroll.setStyleSheet(
            f'QScrollArea {{ border: none; background: {BG_DARK}; }}'
            f'QScrollBar:vertical {{ background: {BG_DARK}; width: 6px; }}'
            'QScrollBar::handle:vertical { background: #555; border-radius: 3px; }'
            'QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical { height: 0; }'
        )
        self._container = QWidget()
        self._container.setStyleSheet(f'background: {BG_DARK};')
        self._layout = QVBoxLayout(self._container)
        self._layout.setContentsMargins(4, 4, 4, 4)
        self._layout.setSpacing(3)
        self._layout.addStretch()
        self._scroll.setWidget(self._container)
        outer.addWidget(self._scroll, stretch=1)

    def set_threads(self, items: list, checked_ids: set) -> None:
        self._updating = True
        while self._layout.count() > 1:
            item = self._layout.takeAt(0)
            if item.widget():
                item.widget().deleteLater()
        self._rows.clear()

        for tidx, name, color, peak in items:
            row = QWidget()
            row.setStyleSheet(f'background: {BG_DARK}; border: none;')
            rl = QHBoxLayout(row)
            rl.setContentsMargins(2, 1, 2, 1)
            rl.setSpacing(5)

            chk = QCheckBox()
            chk.setChecked(tidx in checked_ids)
            chk.setStyleSheet(
                'QCheckBox { background: transparent; border: none; }'
                'QCheckBox::indicator { width: 11px; height: 11px; }'
                f'QCheckBox::indicator:checked {{ background: {color}; '
                f'border: 1px solid {color}; border-radius: 2px; }}'
                'QCheckBox::indicator:unchecked { background: #2a2a2a; '
                'border: 1px solid #666; border-radius: 2px; }'
            )
            chk.toggled.connect(self._emit_if_not_updating)
            rl.addWidget(chk)

            sw = QLabel()
            sw.setFixedSize(10, 10)
            sw.setStyleSheet(f'background: {color}; border-radius: 2px;')
            rl.addWidget(sw)

            lbl = QLabel(f'{name}  {_fmt_bytes(peak)}')
            lbl.setStyleSheet(
                f'color: {_INFO_TEXT}; font-size: 7pt; font-family: monospace; border: none;')
            lbl.setWordWrap(False)
            rl.addWidget(lbl)
            rl.addStretch()

            self._rows[tidx] = (row, chk, name.lower())
            self._layout.insertWidget(self._layout.count() - 1, row)

        self._updating = False

    def _emit_if_not_updating(self) -> None:
        if not self._updating:
            self.selection_changed.emit()

    def selected_ids(self) -> set:
        return {tidx for tidx, (_, chk, _) in self._rows.items() if chk.isChecked()}

    def set_filter(self, text: str) -> None:
        needle = (text or '').strip().lower()
        for row, _, name_l in self._rows.values():
            row.setVisible((not needle) or (needle in name_l))


# ── Chart widget ─────────────────────────────────────────────────────────────
class _ChartWidget(QWidget):
    _PL, _PR, _PT, _PB = 62, 12, 24, 30

    def __init__(self, title: str, y_formatter: Callable = None, parent=None):
        super().__init__(parent)
        self._title = title
        self._y_fmt = y_formatter or _fmt_bytes
        self._series: list = []
        self._t_end = 1.0
        self._y_max = 1.0
        self._hover_pos = None
        self.setMinimumHeight(80)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)
        self.setStyleSheet(f'background: {BG_DARK};')
        self.setMouseTracking(True)

    def set_data(self, series: list, t_end: float) -> None:
        self._series = series
        self._t_end = max(t_end, 1.0)
        all_vals = [v for _, _, pts in series for _, v in pts]
        self._y_max = max(all_vals) * 1.15 if all_vals else 1.0
        self.update()

    def mouseMoveEvent(self, e): self._hover_pos = e.position(); self.update()
    def leaveEvent(self, e): self._hover_pos = None; self.update()

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing, True)
        p.fillRect(self.rect(), QColor(BG_DARK))
        W, H = self.width(), self.height()
        PL, PR, PT, PB = self._PL, self._PR, self._PT, self._PB
        cw = W - PL - PR; ch = H - PT - PB
        if cw <= 0 or ch <= 0: return

        def _tx(t): return PL + t / self._t_end * cw
        def _ty(v): return PT + ch - (v / self._y_max * ch)

        p.fillRect(PL, PT, cw, ch, QColor(BG_PANEL))
        fsm = QFont('monospace', 7); p.setFont(fsm); fm = QFontMetrics(fsm)
        pg = QPen(QColor(SEP_COLOR)); pg.setWidth(1)
        for i in range(5):
            frac = i / 4.0; y = PT + ch * (1.0 - frac)
            p.setPen(pg); p.drawLine(PL, int(y), PL + cw, int(y))
            lbl = self._y_fmt(int(self._y_max * frac))
            p.setPen(QColor(_AXIS_CLR)); tw = fm.horizontalAdvance(lbl)
            p.drawText(PL - tw - 4, int(y) + fm.height() // 2, lbl)
        p.setPen(QColor(_AXIS_CLR))
        for frac in (0.0, 0.25, 0.5, 0.75, 1.0):
            t = self._t_end * frac; x = int(_tx(t)); lbl = fmt_time(t)
            lw = fm.horizontalAdvance(lbl); p.drawText(max(PL, x - lw // 2), H - 4, lbl)
        ft = QFont('monospace', 8); ft.setBold(True); p.setFont(ft)
        p.setPen(QColor(GOLD)); p.drawText(PL, PT - 5, self._title)
        for _, color, pts in self._series:
            if not pts: continue
            pen = QPen(QColor(color)); pen.setWidth(2); p.setPen(pen)
            poly = QPolygonF()
            for ts, val in pts: poly.append(QPointF(_tx(ts), _ty(val)))
            p.drawPolyline(poly)

        p.setPen(QPen(QColor(SEP_COLOR))); p.drawRect(PL, PT, cw, ch)
        if not any(pts for _, _, pts in self._series):
            p.setPen(QColor(_INFO_TEXT)); p.setFont(QFont('monospace', 8))
            p.drawText(self.rect(), Qt.AlignCenter, 'No data'); return
        if self._hover_pos is not None:
            mx = self._hover_pos.x(); my = self._hover_pos.y()
            if PL <= mx <= PL + cw and PT <= my <= PT + ch:
                t_hover = (mx - PL) / cw * self._t_end
                pv = QPen(QColor(TEXT_COLOR)); pv.setStyle(Qt.DashLine); pv.setWidth(1)
                p.setPen(pv); p.drawLine(int(mx), PT, int(mx), PT + ch)
                ph = QPen(QColor(_INFO_TEXT)); ph.setStyle(Qt.DotLine); ph.setWidth(1)
                p.setPen(ph); p.drawLine(PL, int(my), PL + cw, int(my))
                entries = []
                for label, color, pts in self._series:
                    if not pts: continue
                    val = _interpolate(pts, t_hover)
                    if val is not None:
                        ty_dot = _ty(val)
                        p.setPen(QPen(QColor(BG_DARK))); p.setBrush(QBrush(QColor(color)))
                        p.drawEllipse(QPointF(mx, ty_dot), 5, 5)
                        entries.append((color, label, val))
                self._draw_tooltip(p, mx, my, PL, PT, cw, ch, H, t_hover, entries, fm)

    def _draw_tooltip(self, p, mx, my, PL, PT, cw, ch, H, t_hover, entries, fm):
        font = QFont('monospace', 8); p.setFont(font); fm2 = QFontMetrics(font)
        line_h = fm2.height() + 4
        text_lines = [(None, f't = {fmt_time(t_hover)}')]
        _MAX = 8; trunc = len(entries) > _MAX
        for color, label, val in entries[:_MAX]:
            text_lines.append((color, f'{label}: {self._y_fmt(int(val))}'))
        if trunc:
            text_lines.append((None, f'... +{len(entries) - _MAX} more'))
        max_w = max(fm2.horizontalAdvance(t) for _, t in text_lines) + 28
        box_h = len(text_lines) * line_h + 10
        tx = int(mx) + 14; ty = int(my) - box_h // 2
        if tx + max_w > PL + cw - 4: tx = int(mx) - max_w - 14
        ty = max(PT + 2, min(ty, PT + ch - box_h - 2))
        p.setOpacity(0.95); p.fillRect(tx, ty, max_w, box_h, QColor('#f5f5f5'))
        p.setOpacity(1.0); p.setPen(QPen(QColor('#444444'))); p.drawRect(tx, ty, max_w, box_h)
        y = ty + line_h
        for color, txt in text_lines:
            if color is None:
                p.setPen(QColor('#1a1a1a')); p.drawText(tx + 6, y, txt)
            else:
                p.fillRect(tx + 6, y - fm2.ascent() + 2, 8, 8, QColor(color))
                p.setPen(QColor('#000000')); p.drawText(tx + 18, y, txt)
            y += line_h


# ── Stacked bar widget ────────────────────────────────────────────────────────
class _StackedBarWidget(QWidget):
    def __init__(self, bar_h: int = 20, parent=None):
        super().__init__(parent)
        self._sections: list = []
        self._total: int = 0
        self._bar_h = bar_h
        self.setFixedHeight(bar_h + 30)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        self.setStyleSheet(f'background: {BG_DARK};')

    def set_data(self, sections: list, total: int) -> None:
        self._sections = sections; self._total = max(total, 1); self.update()

    def paintEvent(self, _):
        p = QPainter(self); p.setRenderHint(QPainter.Antialiasing, False)
        p.fillRect(self.rect(), QColor(BG_DARK))
        W = self.width(); PAD_L, PAD_R, PAD_T = 6, 6, 2
        bar_h = self._bar_h; bw = W - PAD_L - PAD_R
        fsm = QFont('monospace', 6); p.setFont(fsm); fm = QFontMetrics(fsm)
        x = PAD_L
        for color, label, size in self._sections:
            if size <= 0: continue
            seg_w = max(1, int(size / self._total * bw))
            p.fillRect(x, PAD_T, seg_w, bar_h, QColor(color))
            if seg_w > 38:
                p.setPen(QColor(TEXT_COLOR))
                p.drawText(x + 2, PAD_T + 1, seg_w - 4, bar_h - 2,
                           Qt.AlignLeft | Qt.AlignVCenter,
                           f'{label.replace(chr(10), " ")}\n{_fmt_bytes(size)}')
            x += seg_w
        p.setPen(QPen(QColor(SEP_COLOR))); p.drawRect(PAD_L, PAD_T, bw, bar_h)
        x_leg = PAD_L; y_leg = PAD_T + bar_h + 3
        for color, label, size in self._sections:
            if size <= 0: continue
            p.fillRect(x_leg, y_leg, 7, 7, QColor(color))
            p.setPen(QColor(_AXIS_CLR))
            txt = f'{label.replace(chr(10), "+")}:{_fmt_bytes(size)}'
            p.drawText(x_leg + 9, y_leg + 7, txt)
            x_leg += fm.horizontalAdvance(txt) + 14
            if x_leg > W - 50: break


# ── Main Memory Dashboard ─────────────────────────────────────────────────────
class MemoryDashboard(QWidget):
    """
    4-Panel Memory Dashboard — full parity with the legacy MemoryWidget.

    ┌──────────────────────────┬──────────────────────────┐
    │  Thread Stacks           │  Per-Thread Heap          │
    │  [chart] [selector]      │  [chart] [selector]       │
    ├──────────────────────────┼──────────────────────────┤
    │  Memory Slab             │  Dynamic RAM %            │
    │  [chart] [vert legend]   │  [chart] [vert legend]    │
    └──────────────────────────┴──────────────────────────┘
    ┌──────────────────────────────────────────────────────┐
    │  System Overview (scrollable, bright text)           │
    └──────────────────────────────────────────────────────┘
    """

    def __init__(self, parent=None):
        super().__init__(parent)
        self._trace_data: Optional[TraceData] = None
        self.setWindowTitle('Memory Utilization')
        self.resize(1200, 860)
        self.setStyleSheet(f'background: {BG_DARK};')

        _container = QWidget(self)
        _container.setStyleSheet(f'background: {BG_DARK};')
        _outer = QVBoxLayout(self)
        _outer.setContentsMargins(0, 0, 0, 0)
        _outer.addWidget(_container)

        root = QVBoxLayout(_container)
        root.setContentsMargins(8, 8, 8, 8)
        root.setSpacing(6)

        # Title bar
        self._title_bar = QLabel(
            '  \U0001f9e0  Memory Dashboard  \u2014  '
            'Stack \u00b7 Heap \u00b7 Slab \u00b7 Dynamic RAM \u00b7 System')
        self._title_bar.setStyleSheet(
            f'color: {GOLD}; font-weight: bold; font-size: 11pt; '
            f'background: {BG_PANEL}; padding: 7px 10px; border-radius: 4px;')
        root.addWidget(self._title_bar)

        grid = QGridLayout()
        grid.setSpacing(6)
        grid.setColumnStretch(0, 1); grid.setColumnStretch(1, 1)
        grid.setRowStretch(0, 1); grid.setRowStretch(1, 1)

        # ── Q1: Per-Thread Stack ──────────────────────────────────────────────
        self._stack_chart = _ChartWidget('Per-Thread Stack Usage (bytes)', _fmt_bytes)
        self._stack_selector = _StackThreadSelector()
        self._stack_stat_label = _lbl('Max stack: \u2014', _INFO_TEXT)
        self._stack_all_items: list = []
        self._stack_selected_ids: set = set()
        self._stack_t_end: float = 1.0

        self._stack_top_combo = QComboBox()
        self._stack_top_combo.addItems(['Top 5', 'Top 10', 'Top 15', 'All'])
        self._stack_top_combo.setStyleSheet(
            f'color: {_INFO_TEXT}; background: {BG_DARK}; font-size: 8pt; '
            f'font-family: monospace; border: 1px solid {SEP_COLOR}; padding: 2px;')
        self._stack_top_combo.currentTextChanged.connect(self._on_stack_filter_changed)

        self._stack_search = QLineEdit()
        self._stack_search.setPlaceholderText('Search thread...')
        self._stack_search.setStyleSheet(
            f'color: {_INFO_TEXT}; background: {BG_DARK}; font-size: 8pt; '
            f'font-family: monospace; border: 1px solid {SEP_COLOR}; padding: 2px;')
        self._stack_search.textChanged.connect(self._stack_selector.set_filter)
        self._stack_selector.selection_changed.connect(self._on_stack_selection_changed)

        q1_inner = QWidget()
        q1_inner.setStyleSheet(f'background: {BG_PANEL}; border: none;')
        q1_vbox = QVBoxLayout(q1_inner)
        q1_vbox.setContentsMargins(4, 4, 4, 4); q1_vbox.setSpacing(3)
        q1_hdr = QLabel('  Per-Thread Stack Usage')
        q1_hdr.setStyleSheet(
            f'color: {GOLD}; font-weight: bold; font-size: 9pt; '
            f'background: {BG_HEADER}; padding: 4px 6px; border: none; border-radius: 2px;')
        q1_vbox.addWidget(q1_hdr)
        q1_ctrl = QHBoxLayout(); q1_ctrl.setSpacing(4)
        q1_ctrl.addWidget(QLabel('Show:')); q1_ctrl.addWidget(self._stack_top_combo)
        q1_ctrl.addWidget(self._stack_search, stretch=1)
        q1_vbox.addLayout(q1_ctrl)
        q1_body = QHBoxLayout(); q1_body.setSpacing(4)
        q1_body.addWidget(self._stack_chart, stretch=1)
        q1_body.addWidget(self._stack_selector)
        q1_vbox.addLayout(q1_body, stretch=1)
        q1_vbox.addWidget(_sep()); q1_vbox.addWidget(self._stack_stat_label)
        grid.addWidget(q1_inner, 0, 0)

        # ── Q2: Per-Thread Heap ───────────────────────────────────────────────
        self._heap_chart = _ChartWidget('Heap Memory (bytes)', _fmt_bytes)
        self._heap_legend = _VertLegend()
        self._heap_stats_label = _lbl('Peak alloc: \u2014  |  HWM: \u2014  |  Free (last): \u2014', _INFO_TEXT)
        self._heap_thread_label = _lbl('Active threads: \u2014', _INFO_TEXT)
        self._heap_thread_chart = _ChartWidget('Per-Thread Heap Usage (bytes, peak HWM)', _fmt_bytes)
        self._heap_selector = _StackThreadSelector('Visible heap lines')
        self._heap_thread_stat_label = _lbl('Max heap: \u2014', _INFO_TEXT)
        self._heap_all_items: list = []
        self._heap_selected_ids: set = set()
        self._heap_t_end: float = 1.0

        self._heap_top_combo = QComboBox()
        self._heap_top_combo.addItems(['Top 5', 'Top 10', 'Top 15', 'All'])
        self._heap_top_combo.setStyleSheet(
            f'color: {_INFO_TEXT}; background: {BG_DARK}; font-size: 8pt; '
            f'font-family: monospace; border: 1px solid {SEP_COLOR}; padding: 2px;')
        self._heap_top_combo.currentTextChanged.connect(self._on_heap_filter_changed)

        self._heap_search = QLineEdit()
        self._heap_search.setPlaceholderText('Search thread...')
        self._heap_search.setStyleSheet(
            f'color: {_INFO_TEXT}; background: {BG_DARK}; font-size: 8pt; '
            f'font-family: monospace; border: 1px solid {SEP_COLOR}; padding: 2px;')
        self._heap_search.textChanged.connect(self._heap_selector.set_filter)
        self._heap_selector.selection_changed.connect(self._on_heap_selection_changed)

        q2_inner = QWidget()
        q2_inner.setStyleSheet(f'background: {BG_PANEL}; border: none;')
        q2_vbox = QVBoxLayout(q2_inner)
        q2_vbox.setContentsMargins(4, 4, 4, 4); q2_vbox.setSpacing(3)
        q2_hdr = QLabel('  Per-Thread Heap Usage  [current outstanding bytes]')
        q2_hdr.setStyleSheet(
            f'color: {GOLD}; font-weight: bold; font-size: 9pt; '
            f'background: {BG_HEADER}; padding: 4px 6px; border: none; border-radius: 2px;')
        q2_vbox.addWidget(q2_hdr)
        q2_ctrl = QHBoxLayout(); q2_ctrl.setSpacing(4)
        q2_ctrl.addWidget(QLabel('Show:')); q2_ctrl.addWidget(self._heap_top_combo)
        q2_ctrl.addWidget(self._heap_search, stretch=1)
        q2_vbox.addLayout(q2_ctrl)
        q2_body = QHBoxLayout(); q2_body.setSpacing(4)
        q2_body.addWidget(self._heap_thread_chart, stretch=1)
        q2_body.addWidget(self._heap_selector)
        q2_vbox.addLayout(q2_body, stretch=1)
        q2_vbox.addWidget(_sep()); q2_vbox.addWidget(self._heap_thread_stat_label)
        q2_vbox.addWidget(_sep()); q2_vbox.addWidget(self._heap_stats_label)
        grid.addWidget(q2_inner, 0, 1)

        # ── Q3: Memory Slab ───────────────────────────────────────────────────
        self._slab_chart = _ChartWidget('Memory Slab (blocks)', _fmt_blocks)
        self._slab_legend = _VertLegend()
        self._slab_stats_label = _lbl('Peak used: \u2014  |  Free (last): \u2014', _INFO_TEXT)
        self._slab_config_label = _lbl('Slab config: \u2014', _INFO_TEXT)

        q3_inner = QWidget()
        q3_inner.setStyleSheet(f'background: {BG_PANEL}; border: none;')
        q3_vbox = QVBoxLayout(q3_inner)
        q3_vbox.setContentsMargins(4, 4, 4, 4); q3_vbox.setSpacing(3)
        q3_hdr = QLabel('  Memory Slab')
        q3_hdr.setStyleSheet(
            f'color: {GOLD}; font-weight: bold; font-size: 9pt; '
            f'background: {BG_HEADER}; padding: 4px 6px; border: none; border-radius: 2px;')
        q3_vbox.addWidget(q3_hdr)
        q3_body = QHBoxLayout(); q3_body.setSpacing(4)
        q3_body.addWidget(self._slab_chart, stretch=1)
        q3_body.addWidget(self._slab_legend)
        q3_vbox.addLayout(q3_body, stretch=1)
        q3_vbox.addWidget(_sep()); q3_vbox.addWidget(self._slab_stats_label)
        q3_vbox.addWidget(self._slab_config_label)
        grid.addWidget(q3_inner, 1, 0)

        # ── Q4: Dynamic RAM % ─────────────────────────────────────────────────
        self._dyn_ram_chart = _ChartWidget('Dynamic RAM Usage (%)', _fmt_pct)
        self._dyn_legend = _VertLegend()

        q4_inner = QWidget()
        q4_inner.setStyleSheet(f'background: {BG_PANEL}; border: none;')
        q4_vbox = QVBoxLayout(q4_inner)
        q4_vbox.setContentsMargins(4, 4, 4, 4); q4_vbox.setSpacing(3)
        q4_hdr = QLabel('  Dynamic RAM Usage %  [Heap + Slab combined]')
        q4_hdr.setStyleSheet(
            f'color: {GOLD}; font-weight: bold; font-size: 9pt; '
            f'background: {BG_HEADER}; padding: 4px 6px; border: none; border-radius: 2px;')
        q4_vbox.addWidget(q4_hdr)
        q4_body = QHBoxLayout(); q4_body.setSpacing(4)
        q4_body.addWidget(self._dyn_ram_chart, stretch=1)
        q4_body.addWidget(self._dyn_legend)
        q4_vbox.addLayout(q4_body, stretch=1)
        grid.addWidget(q4_inner, 1, 1)

        # ── Splitter: quadrants ↕ system overview ─────────────────────────────
        _grid_widget = QWidget()
        _grid_widget.setStyleSheet(f'background: {BG_DARK};')
        _grid_layout = QVBoxLayout(_grid_widget)
        _grid_layout.setContentsMargins(0, 0, 0, 0)
        _grid_layout.addLayout(grid)

        _splitter = QSplitter(Qt.Vertical)
        _splitter.setStyleSheet(
            'QSplitter::handle { background: #555555; height: 4px; }'
            'QSplitter::handle:hover { background: #ffffff; }'
        )
        _splitter.setHandleWidth(4)

        sys_outer = QWidget()
        sys_outer.setStyleSheet(f'background: {BG_PANEL}; border: none;')
        sys_vbox = QVBoxLayout(sys_outer)
        sys_vbox.setContentsMargins(8, 6, 8, 6); sys_vbox.setSpacing(4)
        sys_hdr = QLabel('  \U0001f4ca  System Overview')
        sys_hdr.setStyleSheet(
            f'color: {GOLD}; font-weight: bold; font-size: 10pt; '
            f'background: {BG_HEADER}; padding: 5px 8px; border: none; border-radius: 2px;')
        sys_vbox.addWidget(sys_hdr)
        self._sys_overview = QLabel('System overview will appear after loading trace.')
        self._sys_overview.setWordWrap(True)
        self._sys_overview.setAlignment(Qt.AlignTop | Qt.AlignLeft)
        self._sys_overview.setStyleSheet(
            f'color: {_STAT_TEXT}; font-size: 9pt; font-family: monospace; '
            f'border: none; padding: 6px 8px; line-height: 180%;')
        sys_vbox.addWidget(self._sys_overview)

        _splitter.addWidget(_grid_widget)
        _splitter.addWidget(_scroll_wrap(sys_outer))
        _splitter.setStretchFactor(0, 7); _splitter.setStretchFactor(1, 3)
        _splitter.setSizes([560, 240])
        root.addWidget(_splitter, stretch=1)

        self._ram_chart = _ChartWidget('System RAM Overview (bytes)', _fmt_bytes)
        self._mem_map   = _StackedBarWidget(bar_h=20)
        self._rom_bar   = _StackedBarWidget(bar_h=16)
        self._rom_info  = QLabel('No ROM data in trace')
        self._rom_info.setWordWrap(True)

    # ── Public API ─────────────────────────────────────────────────────────
    def load_trace(self, trace_data: TraceData) -> None:
        self._trace_data = trace_data
        td = trace_data.total_duration
        self._update_title_badge(trace_data)

        heap_alloc = [(ts, v) for ts, _, v in trace_data.heap_alloc_events]
        heap_free  = [(ts, v) for ts, _, v in trace_data.heap_free_events]
        heap_hwm   = [(ts, v) for ts, _, v in trace_data.heap_max_events]
        self._heap_chart.set_data([
            ('Allocated', _HEAP_ALLOC, heap_alloc),
            ('Free',      _HEAP_FREE,  heap_free),
            ('High-WM',   _HEAP_HWM,   heap_hwm),
        ], td)
        self._heap_legend.set_items([
            (_HEAP_ALLOC, 'Allocated'), (_HEAP_FREE, 'Free'), (_HEAP_HWM, 'High-WM'),
        ])

        slab_used = [(ts, v) for ts, _, v in trace_data.slab_used_events]
        slab_free = [(ts, v) for ts, _, v in trace_data.slab_free_events]
        slab_max  = [(ts, v) for ts, _, v in trace_data.slab_max_events]
        self._slab_chart.set_data([
            ('Used Blocks', _SLAB_USED, slab_used),
            ('Free Blocks', _SLAB_FREE, slab_free),
            ('Max (HWM)',   _SLAB_MAX,  slab_max),
        ], td)
        self._slab_legend.set_items([
            (_SLAB_USED, 'Used Blocks'), (_SLAB_FREE, 'Free Blocks'), (_SLAB_MAX, 'Max (HWM)'),
        ])

        self._build_stack_chart(trace_data, td)
        self._build_heap_thread_chart(trace_data, td)
        self._build_dynamic_ram_chart(trace_data, td)
        self._build_system_overview(trace_data)
        self._update_quadrant_stats(trace_data, heap_alloc, heap_free, heap_hwm,
                                    slab_used, slab_free)

    # ── Private build methods ───────────────────────────────────────────────
    def _update_title_badge(self, td: TraceData) -> None:
        if td.mmu_enabled:
            badge = (f'  \U0001f9e0  Memory Dashboard  \u2014  '
                     f'Stack \u00b7 Heap \u00b7 Slab \u00b7 Dynamic RAM \u00b7 System'
                     f'    [\U0001f512 MMU: ON | {_fmt_bytes(td.mmu_page_size)} pages'
                     + (' | HW Stack Guard' if td.hw_stack_protection else '') + ']')
        else:
            badge = (f'  \U0001f9e0  Memory Dashboard  \u2014  '
                     f'Stack \u00b7 Heap \u00b7 Slab \u00b7 Dynamic RAM \u00b7 System'
                     f'    [MMU: OFF | Flat Physical Memory]')
        self._title_bar.setText(badge)

    def _build_stack_chart(self, td: TraceData, t_end: float) -> None:
        by_thread: dict = defaultdict(list)
        for ts, tidx, stack_bytes in td.thread_stack_events:
            by_thread[tidx].append((ts, stack_bytes))
        sorted_threads = sorted(
            by_thread.items(), key=lambda kv: max(v for _, v in kv[1]), reverse=True)
        self._stack_t_end = t_end
        self._stack_all_items = []
        for tidx, pts in sorted_threads:
            name = td.thread_name_map.get(tidx, f'Thread {tidx}')
            color = thread_color(tidx)
            peak = max((v for _, v in pts), default=0)
            self._stack_all_items.append((tidx, name, color, pts, peak))
        self._stack_selected_ids = self._default_stack_ids()
        selector_items = [(tidx, name, color, peak)
                          for tidx, name, color, _pts, peak in self._stack_all_items]
        self._stack_selector.set_threads(selector_items, self._stack_selected_ids)
        self._stack_selector.set_filter(self._stack_search.text())
        self._refresh_stack_chart()

    def _stack_top_count(self) -> Optional[int]:
        txt = self._stack_top_combo.currentText()
        if txt == 'All': return None
        try: return int(txt.split()[1])
        except (IndexError, ValueError): return 5

    def _default_stack_ids(self) -> set:
        top_n = self._stack_top_count()
        if top_n is None: return {tidx for tidx, *_ in self._stack_all_items}
        return {tidx for tidx, *_ in self._stack_all_items[:top_n]}

    def _on_stack_filter_changed(self, *_args) -> None:
        self._stack_selected_ids = self._default_stack_ids()
        selector_items = [(tidx, name, color, peak)
                          for tidx, name, color, _pts, peak in self._stack_all_items]
        self._stack_selector.set_threads(selector_items, self._stack_selected_ids)
        self._stack_selector.set_filter(self._stack_search.text())
        self._refresh_stack_chart()

    def _on_stack_selection_changed(self) -> None:
        self._stack_selected_ids = self._stack_selector.selected_ids()
        self._refresh_stack_chart()

    def _refresh_stack_chart(self) -> None:
        series = []; visible = 0
        for tidx, name, color, pts, _peak in self._stack_all_items:
            if tidx in self._stack_selected_ids:
                series.append((name, color, pts)); visible += 1
        self._stack_chart.set_data(series, self._stack_t_end)
        if self._stack_all_items:
            max_peak = max((peak for *_unused, peak in self._stack_all_items), default=0)
            self._stack_stat_label.setText(
                f'Max stack (any thread): {_fmt_bytes(max_peak)}  |  '
                f'Visible lines: {visible}/{len(self._stack_all_items)}  |  '
                f'Mode: {self._stack_top_combo.currentText()}')
        else:
            self._stack_stat_label.setText('Max stack: \u2014  |  No thread stack data')

    def _build_heap_thread_chart(self, td: TraceData, t_end: float) -> None:
        self._heap_t_end = t_end
        self._heap_all_items = []
        alloc_evs = td.thread_heap_alloc_events
        if not alloc_evs:
            self._heap_thread_chart.set_data([], t_end)
            self._heap_thread_stat_label.setText(
                'No per-thread heap data  \u2014  '
                'Enable CONFIG_ZTRACER_HEAP_PER_THREAD=y and rebuild')
            self._heap_selector.set_threads([], set())
            return
        tid_to_idx = td._build_tid_to_idx()
        by_tid: dict = defaultdict(list)
        for ts, tid, size in alloc_evs:
            by_tid[tid].append((ts, size))
        tid_totals = sorted(
            ((tid, sum(s for _, s in evs)) for tid, evs in by_tid.items()),
            key=lambda x: -x[1])
        free_by_tid: dict = defaultdict(list)
        for ts, tid, size in td.thread_heap_free_events:
            if size > 0:
                free_by_tid[tid].append((ts, -size))
        for tid, total in tid_totals:
            alloc_pts = [(ts, +size) for ts, size in by_tid[tid]]
            free_pts  = free_by_tid.get(tid, [])
            merged    = sorted(alloc_pts + free_pts, key=lambda x: x[0])
            running = 0; peak = 0; pts = []
            for ts, delta in merged:
                running = max(0, running + delta)
                peak    = max(peak, running)
                pts.append((ts, peak))
            idx   = tid_to_idx.get(tid)
            name  = td.thread_name_map.get(idx, f'tid_{tid:08x}') \
                    if idx is not None else f'tid_{tid:08x}'
            color = thread_color(idx) if idx is not None else '#aaaaaa'
            self._heap_all_items.append((tid, name, color, pts, peak))
        self._heap_all_items.sort(key=lambda x: -x[4])
        self._heap_selected_ids = self._default_heap_ids()
        selector_items = [(tid, name, color, peak)
                          for tid, name, color, _pts, peak in self._heap_all_items]
        self._heap_selector.set_threads(selector_items, self._heap_selected_ids)
        self._heap_selector.set_filter(self._heap_search.text())
        self._refresh_heap_thread_chart()

    def _heap_top_count(self) -> Optional[int]:
        txt = self._heap_top_combo.currentText()
        if txt == 'All': return None
        try: return int(txt.split()[1])
        except (IndexError, ValueError): return 5

    def _default_heap_ids(self) -> set:
        top_n = self._heap_top_count()
        if top_n is None: return {tid for tid, *_ in self._heap_all_items}
        return {tid for tid, *_ in self._heap_all_items[:top_n]}

    def _on_heap_filter_changed(self, *_args) -> None:
        self._heap_selected_ids = self._default_heap_ids()
        selector_items = [(tid, name, color, total)
                          for tid, name, color, _pts, total in self._heap_all_items]
        self._heap_selector.set_threads(selector_items, self._heap_selected_ids)
        self._heap_selector.set_filter(self._heap_search.text())
        self._refresh_heap_thread_chart()

    def _on_heap_selection_changed(self) -> None:
        self._heap_selected_ids = self._heap_selector.selected_ids()
        self._refresh_heap_thread_chart()

    def _refresh_heap_thread_chart(self) -> None:
        series = []; visible = 0
        for tid, name, color, pts, _total in self._heap_all_items:
            if tid in self._heap_selected_ids:
                series.append((name, color, pts)); visible += 1
        self._heap_thread_chart.set_data(series, self._heap_t_end)
        if self._heap_all_items:
            max_total = max((total for *_unused, total in self._heap_all_items), default=0)
            self._heap_thread_stat_label.setText(
                f'Max heap (any thread): {_fmt_bytes(max_total)}  |  '
                f'Visible lines: {visible}/{len(self._heap_all_items)}  |  '
                f'Mode: {self._heap_top_combo.currentText()}')
        else:
            self._heap_thread_stat_label.setText('Max heap: \u2014  |  No per-thread heap data')

    def _build_dynamic_ram_chart(self, td: TraceData, t_end: float) -> None:
        heap_alloc = [(ts, v) for ts, _, v in td.heap_alloc_events]
        heap_free  = [(ts, v) for ts, _, v in td.heap_free_events]
        slab_used  = [(ts, v) for ts, _, v in td.slab_used_events]
        slab_free  = [(ts, v) for ts, _, v in td.slab_free_events]
        slab_used_map = {ts: v for ts, v in slab_used}
        slab_free_map = {ts: v for ts, v in slab_free}
        # Build a timestamp-keyed lookup for heap_free so that pairing is
        # done by timestamp rather than by list position.  Positional zip()
        # produces incorrect results when the two streams have different
        # lengths (e.g. dropped events in live mode) or different timestamps.
        heap_free_map = {ts: v for ts, v in heap_free}
        used_pct_ts = []; avail_pct_ts = []
        for ts, h_used in heap_alloc:
            # Look up the free value at the same timestamp; fall back to
            # interpolation, then to 0 if no free data is available at all.
            if ts in heap_free_map:
                h_free = heap_free_map[ts]
            elif heap_free:
                h_free = int(_interpolate(heap_free, ts) or 0)
            else:
                h_free = 0
            s_used = slab_used_map.get(ts, 0)
            s_free = slab_free_map.get(ts, 0)
            if ts not in slab_used_map and slab_used:
                s_used = int(_interpolate(slab_used, ts) or 0)
            if ts not in slab_free_map and slab_free:
                s_free = int(_interpolate(slab_free, ts) or 0)
            s_used_bytes = s_used * _SLAB_BLK_SZ; s_free_bytes = s_free * _SLAB_BLK_SZ
            total = h_used + h_free + s_used_bytes + s_free_bytes
            if total > 0:
                pct = int((h_used + s_used_bytes) * 100 / total)
                used_pct_ts.append((ts, min(pct, 100)))
                avail_pct_ts.append((ts, 100 - min(pct, 100)))
        self._dyn_ram_chart.set_data([
            ('Dynamic Used %',      _DYN_USED,  used_pct_ts),
            ('Dynamic Available %', _DYN_AVAIL, avail_pct_ts),
        ], t_end)
        self._dyn_legend.set_items([
            (_DYN_USED, 'Dynamic Used %'), (_DYN_AVAIL, 'Dynamic Avail %'),
        ])

    @staticmethod
    def _compute_peak_stack_total(td: TraceData) -> int:
        peak: dict = {}
        for _, tidx, s in td.thread_stack_events:
            if s > peak.get(tidx, 0): peak[tidx] = s
        return sum(peak.values())

    def _build_system_overview(self, td: TraceData) -> None:
        SEP = '\u2500' * 68
        NL  = '\n'
        lines = [SEP]
        phys_total = td.phys_ram_total or 0
        phys_used  = td.phys_ram_used  or 0
        phys_free  = td.phys_ram_free  or 0
        lines.append(f'  Physical RAM   :  {_fmt_bytes(phys_total)} total')
        lines.append(f'                    {_fmt_bytes(phys_used)} static image  |  {_fmt_bytes(phys_free)} free at boot')
        lines.append(NL)
        binary_size = td.rom_binary_size or 0
        if binary_size > 0:
            lines.append(f'  Binary Image   :  {_fmt_bytes(binary_size)}  (.text + .rodata)')
            lines.append(NL)
        variant = 'XIP  (code in Flash, data in RAM)' if td.is_xip_build else 'Non-XIP  (code + data both in RAM)'
        lines.append(f'  Build Variant  :  {variant}')
        lines.append(NL)
        if td.mmu_enabled:
            guard_str = '  |  HW Stack Guard: ON' if td.hw_stack_protection else ''
            lines.append(f'  MMU            :  ON  |  Page size: {_fmt_bytes(td.mmu_page_size)}{guard_str}')
        else:
            lines.append('  MMU            :  OFF  |  Flat physical memory')
        lines.append(NL)
        if td.demand_paging_enabled:
            vas = td.vas_size or 0; pas = td.pas_size or 0
            vas_info = '\u26a0 VAS > PAS (demand paging needed)' if vas > pas else 'VAS \u2264 PAS (OK)'
            lines.append(f'  Demand Paging  :  ON  |  VAS: {_fmt_bytes(vas)}  |  PAS: {_fmt_bytes(pas)}  |  {vas_info}')
            lines.append(f'                    Page faults: {td.total_page_faults}  |  '
                         f'Free frames: {td.free_page_frames} / {td.total_page_frames}')
            lines.append(NL)
        if td.is_xip_build and (td.rom_total or 0) > 0:
            lines.append(f'  Flash (XIP)    :  {_fmt_bytes(td.rom_binary_size)} used  |  '
                         f'{_fmt_bytes(td.rom_free)} free  |  {_fmt_bytes(td.rom_total)} capacity')
            lines.append(NL)
        heap_alloc_peak = max((v for _, _, v in td.heap_alloc_events), default=0)
        slab_used_peak  = max((v for _, _, v in td.slab_used_events), default=0)
        slab_used_bytes = slab_used_peak * _SLAB_BLK_SZ
        peak_stack      = self._compute_peak_stack_total(td)
        guard_total     = td.guard_band_total
        dynamic_used    = heap_alloc_peak + slab_used_bytes + peak_stack + guard_total
        kernel_static   = max(0, phys_used - dynamic_used)
        lines.append(f'  Kernel+Static  :  {_fmt_bytes(kernel_static)}')
        lines.append(f'  Dynamic RAM    :  {_fmt_bytes(dynamic_used)}  (heap + slab + stacks + guard bands)')
        lines.append(NL)
        n_threads = len(td.thread_name_map)
        if td.thread_name_map:
            names = ',  '.join(td.thread_name_map.values())
            lines.append(f'  Active Threads :  {n_threads}  \u2014  {names}')
        else:
            lines.append(f'  Active Threads :  {n_threads}')
        lines.append(NL); lines.append(SEP)
        self._sys_overview.setText('\n'.join(lines))

    def _update_quadrant_stats(self, td, heap_alloc, heap_free, heap_hwm, slab_used, slab_free):
        n_threads = len(td.thread_name_map)
        peak_alloc = max((v for _, v in heap_alloc), default=0)
        peak_hwm   = max((v for _, v in heap_hwm),   default=0)
        last_free  = heap_free[-1][1] if heap_free else 0
        note = '  \u26a0 near HWM' if peak_hwm > 0 and peak_alloc > 0.8 * peak_hwm else ''
        self._heap_stats_label.setText(
            f'Peak alloc: {_fmt_bytes(peak_alloc)}{note}  |  HWM: {_fmt_bytes(peak_hwm)}  |  Free (last): {_fmt_bytes(last_free)}')
        if n_threads == 0:
            self._heap_thread_label.setText('Active threads: none detected')
        else:
            names = '  |  '.join(td.thread_name_map.values())
            self._heap_thread_label.setText(f'Active threads ({n_threads}):  {names}')

        peak_slab      = max((v for _, v in slab_used), default=0)
        last_slab_free = slab_free[-1][1] if slab_free else 0
        total_blks     = peak_slab + last_slab_free
        self._slab_stats_label.setText(
            f'Peak used: {peak_slab} blks ({_fmt_bytes(peak_slab * _SLAB_BLK_SZ)})  |  Free (last): {last_slab_free} blks')
        self._slab_config_label.setText(
            f'Slab config:  {_SLAB_BLK_SZ}B block size  |  {total_blks} total blocks ({_fmt_bytes(total_blks * _SLAB_BLK_SZ)})')
