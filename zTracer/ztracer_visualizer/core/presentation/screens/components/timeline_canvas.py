# SPDX-License-Identifier: Apache-2.0

"""
@file timeline_canvas.py
@brief Dynamic Multi-Section Timeline Canvas.

Architecture:
  - TimelineCanvas (QWidget)
      ├── _TimeAxisWidget (top ruler, 44 px, redraws on viewport change)
      └── QSplitter (Qt.Vertical) — sections are independently resizable
              ├── CpuCoresSection   (CPU lane blocks, independently scrollable vertically)
              ├── CpuLoadSection    (shaded load polygon curves, 0-100% scale)
              ├── CpuFreqSection    (CPU frequency placeholder)
              └── RangeSelectionSection (two-click range summary)

Each section is a _TimelineSection(QWidget) containing:
  Left:  _SectionYAxis  — frozen label/legend panel (never scrolls horizontally).
  Right: _SectionView   — QGraphicsView (horizontally synchronized, optionally
                          vertically scrollable).

Dynamic alignment:
  - No hardcoded cross-section Y coordinates.  Each section owns its own
    scene coordinate space starting at Y=0.
  - Adding a new section requires only inserting a new _TimelineSection
    subclass into the QSplitter — all surrounding sections reflow automatically.

Horizontal synchronization:
  - All _SectionView instances connect to TimelineViewModel.viewport_changed.
  - Any zoom/pan on any view updates the shared ViewModel, which propagates
    to all other views via the same signal.

Flag-mode interaction gating:
  - _SectionView.mousePressEvent checks vm.flag_mode_active before executing
    flag placement, range selection, or hover preview logic.
  - When flag_mode_active is False, those interactions are completely bypassed.
  - Selection state (sel_start, sel_end, sel_preview) lives exclusively in
    TimelineViewModel — no local copies in any view.
"""

from __future__ import annotations

import math
from typing import Dict, List, Optional, Set

from PySide6.QtCore  import QPointF, QRectF, Qt, Signal
from PySide6.QtGui   import (
    QBrush, QColor, QFont, QFontMetrics, QPainter, QPen, QPicture,
    QPolygonF, QTransform,
)
from PySide6.QtWidgets import (
    QGraphicsItem, QGraphicsScene, QGraphicsView,
    QHBoxLayout, QSizePolicy, QSplitter, QVBoxLayout, QWidget,
)

from core.domain.models.trace import Segment, TraceData
from core.presentation.themes.dark_theme import (
    BG_DARK, BG_HEADER, BG_PANEL, BG_ROW_A, BG_ROW_B,
    CPU_COLORS, DIM_COLOR, GOLD, GRID_COLOR, NUM_CPUS,
    RED_ERR, SEP_COLOR, TEXT_COLOR, THREAD_COLORS,
    ZOOM_IN_FACTOR, ZOOM_OUT_FACTOR, PAN_FRACTION, MIN_RANGE_S,
    fmt_time, thread_color,
)
from core.presentation.viewmodels.timeline_viewmodel import TimelineViewModel

# ── Shared constants ──────────────────────────────────────────────────────────
_SIDEBAR_W      = 155          # px — frozen left label panel width
_Y_SCALE        = 55.0         # pixels per scene-unit (vertical)
_CPU_ROW_H      = 0.52         # scene-units per CPU lane
_CPU_LANE_PAD   = 0.08         # scene-units of vertical padding between adjacent CPU lanes
_LOAD_H_SU      = 2.5          # scene-units for load section height (total)
_LOAD_MARGIN_SU = 0.6          # scene-units reserved at top for header + legend (~33 px)
_LOAD_CHART_SU  = 1.8          # scene-units for the active percentage scale (~99 px)
# Increase _LOAD_CHART_SU to widen the spacing between 0%, 10%, 20% ticks.
# Both the left Y-axis labels and the right load curves use the same formula,
# so they remain in perfect alignment at all resolutions.
_FREQ_H_SU      = 0.7          # scene-units for freq section height
_SEL_H_SU       = 3.8          # scene-units for selection section height
_SEL_FILL       = '#e05252'
_SEL_ALPHA      = 22
_SEL_LINE_COLOR  = '#e05252'   # selection start/end flag color
_PREV_LINE_COLOR = '#e05252'   # preview line color (semi-transparent)
_PREV_LINE_ALPHA = 80          # alpha for preview line
_SCROLL_MAX     = 2_147_483_647


# ─────────────────────────────────────────────────────────────────────────────
# Helpers
# ─────────────────────────────────────────────────────────────────────────────

def _nice_ticks(t_start: float, t_end: float, max_ticks: int = 8) -> List[float]:
    t_range = t_end - t_start
    if t_range <= 0:
        return []
    raw = t_range / max_ticks
    mag = 10 ** math.floor(math.log10(raw))
    n   = raw / mag
    if n < 1.5:   nice = 1.0
    elif n < 3.5: nice = 2.0
    elif n < 7.5: nice = 5.0
    else:         nice = 10.0
    spacing = nice * mag
    first   = math.ceil(t_start / spacing) * spacing
    ticks, t = [], first
    while t <= t_end + spacing * 0.01:
        ticks.append(t)
        t += spacing
    return ticks


def _fmt_tick(t_s: float, t_range: float) -> str:
    if t_range >= 1.0:   return f'{t_s:.1f}s'
    if t_range >= 1e-3:  return f'{t_s * 1e3:.1f}ms'
    return f'{t_s * 1e6:.1f}us'


def _compute_range_summary(t0: float, t1: float,
                            td: TraceData,
                            visible: Optional[Set[int]] = None) -> List[str]:
    dur = t1 - t0
    lines = [f'Range  {fmt_time(t0)} \u2014 {fmt_time(t1)}   \u0394 {fmt_time(dur)}']
    n_sw = sum(1 for ts, _tid, _cpu in td.get_events('thread_switched_in')
               if t0 <= ts <= t1)
    lines.append(f'Context switches : {n_sw}')
    for cpu_id in range(td.n_cpus):
        loads = [ld for ts, cid, ld in td.cpu_load_events
                 if cid == cpu_id and t0 <= ts <= t1]
        if loads:
            lines.append(f'CPU{cpu_id} avg load    : {sum(loads)/len(loads):.1f}%')
    n_mig = sum(1 for ts, _cpu, _tidx in td.migration_events if t0 <= ts <= t1)
    lines.append(f'Migrations       : {n_mig}')
    heap_at = td.heap_alloc_at_ts(t1)
    if heap_at is not None:
        from core.presentation.themes.dark_theme import fmt_bytes
        lines.append(f'Heap alloc       : {fmt_bytes(heap_at)}')
    thread_exec: Dict[str, float] = {}
    for seg in td.segments:
        if not seg.is_cpu_row:
            continue
        if visible is not None and seg.thread_idx not in visible:
            continue
        ov_s = max(seg.start_time, t0)
        ov_e = min(seg.end_time,   t1)
        if ov_e > ov_s:
            thread_exec[seg.label] = thread_exec.get(seg.label, 0.0) + (ov_e - ov_s)
    if thread_exec:
        top = sorted(thread_exec.items(), key=lambda x: -x[1])[:4]
        lines.append('Top threads (exec time in range):')
        for name, exec_t in top:
            pct = exec_t / dur * 100.0 if dur > 0 else 0.0
            lines.append(f'  {name:<20} {fmt_time(exec_t)}  ({pct:.1f}%)')
    return lines


# ─────────────────────────────────────────────────────────────────────────────
# Shared horizontally-synchronized QGraphicsView
# ─────────────────────────────────────────────────────────────────────────────

class _SectionView(QGraphicsView):
    """
    Horizontally-synchronized QGraphicsView for a single timeline section.

    Zoom/pan updates the shared TimelineViewModel, which propagates to all
    other _SectionView instances via viewport_changed.

    Vertical scrolling is enabled per-section (ScrollBarAsNeeded) so that
    sections with many rows (e.g. many CPU cores) can scroll independently.

    Flag-mode gating:
      - mousePressEvent: selection state machine uses ViewModel as SSoT.
      - mouseMoveEvent: emits preview_t to ViewModel when flag_mode_active.
      - leaveEvent: clears preview_t in ViewModel.
    """

    segment_clicked   = Signal(object)
    x_range_changed   = Signal(float, float)
    selection_changed = Signal(object, object)

    def __init__(self, scene: QGraphicsScene,
                 vm: TimelineViewModel,
                 vertical_scroll: bool = False,
                 parent=None):
        super().__init__(scene, parent)
        self._vm  = vm
        self._dur = 1.0
        self._td: Optional[TraceData] = None
        self._x_scale = 100.0

        self.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.setVerticalScrollBarPolicy(
            Qt.ScrollBarAsNeeded if vertical_scroll else Qt.ScrollBarAlwaysOff)
        self.setRenderHint(QPainter.Antialiasing, False)
        self.setOptimizationFlag(QGraphicsView.DontAdjustForAntialiasing, True)
        self.setViewportUpdateMode(QGraphicsView.SmartViewportUpdate)
        self.setDragMode(QGraphicsView.NoDrag)
        self.setFocusPolicy(Qt.StrongFocus)
        self.setBackgroundBrush(QBrush(QColor(BG_DARK)))
        self.setAlignment(Qt.AlignLeft | Qt.AlignTop)
        self.setMouseTracking(True)
        self._apply_transform()

        # Connect to shared ViewModel for horizontal sync
        vm.viewport_changed.connect(self._on_viewport_changed)

    def _apply_transform(self) -> None:
        t = QTransform()
        t.scale(self._x_scale, _Y_SCALE)
        self.setTransform(t)

    def _visible_x_range(self):
        vp    = self.viewport()
        left  = self.mapToScene(0, 0).x()
        right = self.mapToScene(vp.width(), 0).x()
        return left, right

    def _scroll_to(self, t_start: float) -> None:
        vp_w    = max(self.viewport().width(), 1)
        scene_w = min(int(self._dur * 1.02 * self._x_scale), _SCROLL_MAX)
        sb      = self.horizontalScrollBar()
        max_r   = max(0, scene_w - vp_w)
        sb.setRange(0, max_r)
        sb.setValue(min(int(t_start * self._x_scale), max_r))

    def load_trace(self, td: TraceData) -> None:
        self._td  = td
        self._dur = td.total_duration
        vp_w = max(self.viewport().width(), 1)
        self._x_scale = vp_w / max(self._dur * 1.01, 1.0)
        self._apply_transform()
        self._scroll_to(0.0)

    def update_live_trace(self, td: TraceData) -> None:
        """Refresh trace data for a live tick without resetting zoom/scroll."""
        self._td  = td
        self._dur = td.total_duration
        self._on_viewport_changed(self._vm.t_start, self._vm.t_end)

    def _on_viewport_changed(self, t_start: float, t_end: float) -> None:
        """Receive horizontal sync from ViewModel — update transform and scroll."""
        vp_w = max(self.viewport().width(), 1)
        self._x_scale = vp_w / max(t_end - t_start, MIN_RANGE_S)
        self._apply_transform()
        self._scroll_to(t_start)

    def zoom(self, factor: float, center_x: Optional[float] = None) -> None:
        t_start, t_end = self._visible_x_range()
        t_range   = t_end - t_start
        new_range = max(MIN_RANGE_S, min(t_range * factor, self._dur * 1.1))
        if center_x is None:
            center_x = (t_start + t_end) / 2
        new_start = center_x - new_range / 2
        new_end   = center_x + new_range / 2
        max_end   = self._dur * 1.01
        if new_start < 0:
            new_start = 0.0
            new_end   = new_range
        if new_end > max_end:
            new_end   = max_end
            new_start = max(0.0, new_end - new_range)
        self._vm.set_viewport(new_start, new_end)

    def pan(self, fraction: float) -> None:
        t_start, t_end = self._visible_x_range()
        t_range   = t_end - t_start
        new_start = t_start + t_range * fraction
        max_end   = self._dur * 1.01
        if new_start < 0:
            new_start = 0.0
        if new_start + t_range > max_end:
            new_start = max(0.0, max_end - t_range)
        self._vm.set_viewport(new_start, new_start + t_range)

    def fit(self) -> None:
        self._vm.set_viewport(0.0, self._dur)

    def jump_to_start(self) -> None:
        t_range = self._visible_x_range()[1] - self._visible_x_range()[0]
        self._vm.set_viewport(0.0, t_range)

    def jump_to_end(self) -> None:
        t_start, t_end = self._visible_x_range()
        t_range   = t_end - t_start
        new_start = max(0.0, self._dur * 1.01 - t_range)
        self._vm.set_viewport(new_start, new_start + t_range)

    def keyPressEvent(self, event) -> None:
        key = event.key()
        # Up / W → Zoom IN (smaller range = more detail)
        # Down / S → Zoom OUT (larger range = less detail)
        # ZOOM_OUT_FACTOR (0.5) shrinks the visible range → zooms IN.
        # ZOOM_IN_FACTOR  (2.0) expands the visible range → zooms OUT.
        if key in (Qt.Key_W, Qt.Key_Up):
            self.zoom(ZOOM_OUT_FACTOR)   # Zoom IN
        elif key in (Qt.Key_S, Qt.Key_Down):
            self.zoom(ZOOM_IN_FACTOR)    # Zoom OUT
        elif key in (Qt.Key_A, Qt.Key_Left):
            self.pan(-PAN_FRACTION)
        elif key in (Qt.Key_D, Qt.Key_Right):
            self.pan(PAN_FRACTION)
        elif key == Qt.Key_F:
            self.fit()
        elif key == Qt.Key_Home:
            self.jump_to_start()
        elif key == Qt.Key_End:
            self.jump_to_end()
        else:
            super().keyPressEvent(event)

    def wheelEvent(self, event) -> None:
        delta = event.angleDelta().y()
        if delta == 0:
            super().wheelEvent(event)
            return
        cursor_scene = self.mapToScene(event.position().toPoint())
        # Scroll UP (delta > 0) → Zoom IN (ZOOM_OUT_FACTOR shrinks range)
        # Scroll DOWN (delta < 0) → Zoom OUT (ZOOM_IN_FACTOR expands range)
        factor = ZOOM_OUT_FACTOR if delta > 0 else ZOOM_IN_FACTOR
        self.zoom(factor, center_x=cursor_scene.x())

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.LeftButton:
            scene_pt = self.mapToScene(event.pos())
            t        = scene_pt.x()

            # ── Flag-mode interaction gate ─────────────────────────────────
            # Selection state machine uses the ViewModel as SSoT.
            # No local sel_start/sel_end copies — all state lives in the VM.
            if self._vm.flag_mode_active and 0.0 <= t <= self._dur * 1.01:
                start_t = self._vm.sel_start
                end_t   = self._vm.sel_end
                if start_t is None:
                    self._vm.set_selection(t, None)
                elif end_t is None:
                    if t > start_t:
                        self._vm.set_selection(start_t, t)
                    else:
                        self._vm.set_selection(t, None)
                else:
                    self._vm.set_selection(t, None)

            # Segment selection is always active (not gated by flag mode)
            self._on_segment_click(scene_pt, t)
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event) -> None:
        if self._vm.flag_mode_active and self._dur > 0:
            t = self.mapToScene(event.pos()).x()
            if 0.0 <= t <= self._dur * 1.01:
                # Show preview only when start is set but end is not
                preview_t = t if self._vm.sel_end is None else None
                self._vm.set_preview(preview_t)
            else:
                self._vm.set_preview(None)
        super().mouseMoveEvent(event)

    def leaveEvent(self, event) -> None:
        if self._vm.flag_mode_active:
            self._vm.set_preview(None)
        super().leaveEvent(event)

    def _on_segment_click(self, scene_pt, t: float) -> None:
        """Override in subclasses to handle segment selection."""
        pass

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        if self._td is None:
            return
        t_start, t_end = self._visible_x_range()
        vp_w = max(self.viewport().width(), 1)
        self._x_scale = vp_w / max(t_end - t_start, MIN_RANGE_S)
        self._apply_transform()


# ─────────────────────────────────────────────────────────────────────────────
# Section Y-axis label panel (frozen left sidebar per section)
# ─────────────────────────────────────────────────────────────────────────────

class _SectionYAxis(QWidget):
    """
    Frozen left label panel for a single timeline section.
    Subclasses override paintEvent to draw section-specific labels.
    """

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setFixedWidth(_SIDEBAR_W)
        self.setStyleSheet(f'background: {BG_PANEL};')

    def paintEvent(self, event) -> None:
        p = QPainter(self)
        p.fillRect(self.rect(), QColor(BG_PANEL))
        p.setPen(QPen(QColor(SEP_COLOR)))
        p.drawLine(self.width() - 1, 0, self.width() - 1, self.height())


# ─────────────────────────────────────────────────────────────────────────────
# Base section widget
# ─────────────────────────────────────────────────────────────────────────────

class _TimelineSection(QWidget):
    """
    Base class for a single horizontal timeline section.

    Layout: [_SectionYAxis (fixed)] | [_SectionView (expanding)]
    """

    def __init__(self, vm: TimelineViewModel,
                 scene: QGraphicsScene,
                 yaxis: _SectionYAxis,
                 vertical_scroll: bool = False,
                 parent=None):
        super().__init__(parent)
        self._vm    = vm
        self._scene = scene
        self._yaxis = yaxis
        self._view  = _SectionView(scene, vm, vertical_scroll=vertical_scroll, parent=self)

        hl = QHBoxLayout(self)
        hl.setContentsMargins(0, 0, 0, 0)
        hl.setSpacing(0)
        hl.addWidget(yaxis)
        hl.addWidget(self._view)

    def load_trace(self, td: TraceData) -> None:
        self._view.load_trace(td)

    def update_live_trace(self, td: TraceData) -> None:
        """Refresh trace data for a live tick without resetting zoom/scroll."""
        self._view.update_live_trace(td)

    @property
    def view(self) -> _SectionView:
        return self._view


# ─────────────────────────────────────────────────────────────────────────────
# CPU Cores Section
# ─────────────────────────────────────────────────────────────────────────────

class _CpuCoresYAxis(_SectionYAxis):
    """Left panel for CPU Cores: draws '> CPU Cores' header and per-CPU labels."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self._n_cpus = NUM_CPUS

    def set_n_cpus(self, n: int) -> None:
        self._n_cpus = n
        self.update()

    def paintEvent(self, event) -> None:
        p = QPainter(self)
        p.fillRect(self.rect(), QColor(BG_PANEL))
        font_hdr = QFont('monospace', 8)
        font_hdr.setBold(True)
        font_lbl = QFont('monospace', 8)
        fm_hdr   = QFontMetrics(font_hdr)
        fm_lbl   = QFontMetrics(font_lbl)

        # Section header
        p.setFont(font_hdr)
        p.setPen(QColor(GOLD))
        p.drawText(4, fm_hdr.height() + 2, '> CPU Cores')

        # Per-CPU labels — Y positions match the scene rows exactly
        for i in range(self._n_cpus):
            cy = int((i + 0.5) * _CPU_ROW_H * _Y_SCALE) + fm_hdr.height() + 8
            p.setFont(font_lbl)
            p.setPen(QColor(CPU_COLORS[i % len(CPU_COLORS)]))
            p.drawText(10, cy + fm_lbl.height() // 2, f'CPU {i}:')

        p.setPen(QPen(QColor(SEP_COLOR)))
        p.drawLine(self.width() - 1, 0, self.width() - 1, self.height())


class _CpuCoresSegmentItem(QGraphicsItem):
    """CPU thread segments — rendered once to QPicture per visibility change."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self._pic  = QPicture()
        self._segs: List[Segment] = []
        self._rect = QRectF(0, 0, 1, 1)
        self.setFlag(QGraphicsItem.ItemUsesExtendedStyleOption, True)

    def set_data(self, segments: List[Segment], dur: float, n_cpus: int) -> None:
        self._rect = QRectF(0, 0, dur * 1.02, n_cpus * _CPU_ROW_H)
        self._segs = [s for s in segments if s.is_cpu_row]
        self._pic  = QPicture()
        p = QPainter(self._pic)
        p.setRenderHint(QPainter.Antialiasing, False)
        # _CPU_LANE_PAD adds a consistent vertical gap between adjacent CPU lanes.
        for seg in self._segs:
            y = seg.core_id * _CPU_ROW_H
            p.fillRect(
                QRectF(seg.start_time,
                       y + _CPU_LANE_PAD / 2,
                       seg.duration,
                       _CPU_ROW_H - _CPU_LANE_PAD),
                QColor(seg.color))
        p.end()
        self.update()

    def boundingRect(self) -> QRectF:
        return self._rect

    def paint(self, painter, option, widget=None) -> None:
        painter.drawPicture(QPointF(0, 0), self._pic)
        if not self._segs:
            return
        transform = painter.worldTransform()
        exposed   = option.exposedRect if option is not None else self._rect
        font = QFont('monospace', 7)
        font.setBold(True)
        painter.save()
        painter.setWorldMatrixEnabled(False)
        painter.setFont(font)
        for seg in self._segs:
            y  = seg.core_id * _CPU_ROW_H
            sr = QRectF(seg.start_time, y, seg.duration, _CPU_ROW_H)
            if not sr.intersects(exposed):
                continue
            dev_rect = transform.mapRect(sr)
            if dev_rect.width() < 20:
                continue
            painter.setPen(QColor(BG_DARK))
            painter.drawText(dev_rect.toRect(),
                             Qt.AlignCenter | Qt.TextSingleLine, seg.label)
        painter.restore()


class _MigrationItem(QGraphicsItem):
    def __init__(self, parent=None):
        super().__init__(parent)
        self._pic  = QPicture()
        self._rect = QRectF()

    def set_data(self, migration_events: list, dur: float, n_cpus: int) -> None:
        self._rect = QRectF(0, 0, dur * 1.02, n_cpus * _CPU_ROW_H)
        self._pic  = QPicture()
        p = QPainter(self._pic)
        pen = QPen(QColor(RED_ERR))
        pen.setWidthF(0.008)
        p.setPen(pen)
        for ts, cpu_id, tidx in migration_events:
            if cpu_id < n_cpus:
                y = cpu_id * _CPU_ROW_H
                p.drawLine(QPointF(ts, y), QPointF(ts, y + _CPU_ROW_H))
        p.end()
        self.update()

    def boundingRect(self) -> QRectF:
        return self._rect

    def paint(self, painter, option, widget=None) -> None:
        painter.drawPicture(QPointF(0, 0), self._pic)


class _FlagItem(QGraphicsItem):
    def __init__(self, total_h: float = 1.0, parent=None):
        super().__init__(parent)
        self._flags: List[float] = []
        self._dur     = 1.0
        self._total_h = total_h
        self._rect    = QRectF()

    def set_data(self, flags: List[float], dur: float) -> None:
        self._flags = flags
        self._dur   = dur
        self._rect  = QRectF(0, 0, dur * 1.02, self._total_h)
        self.update()

    def boundingRect(self) -> QRectF:
        return self._rect

    def paint(self, painter, option, widget=None) -> None:
        if not self._flags:
            return
        pen = QPen(QColor(RED_ERR), 0, Qt.DashLine)
        painter.setPen(pen)
        for t in self._flags:
            painter.drawLine(QPointF(t, 0), QPointF(t, self._total_h))


class _CpuCoresSectionView(_SectionView):
    """Specialized view for CPU Cores — handles segment click selection."""

    segment_clicked = Signal(object)

    def __init__(self, scene, vm, parent=None):
        super().__init__(scene, vm, vertical_scroll=True, parent=parent)
        self._n_cpus = NUM_CPUS

    def set_n_cpus(self, n: int) -> None:
        self._n_cpus = n

    def _on_segment_click(self, scene_pt, t: float) -> None:
        if self._td is None:
            return
        scene_y     = scene_pt.y()
        clicked_cpu = int(scene_y / _CPU_ROW_H)
        if 0 <= clicked_cpu < self._n_cpus:
            for s in self._td.segments:
                if (s.is_cpu_row and s.core_id == clicked_cpu
                        and s.start_time <= t <= s.end_time):
                    self.segment_clicked.emit(s)
                    return
        self.segment_clicked.emit(None)


class CpuCoresSection(_TimelineSection):
    """
    CPU Cores section — thread execution blocks.

    Independently vertically scrollable: if there are many CPU cores,
    the user can scroll this section vertically while Load/Freq/Selection
    remain visible below.
    """

    segment_clicked = Signal(object)

    def __init__(self, vm: TimelineViewModel, parent=None):
        self._n_cpus = NUM_CPUS
        scene = QGraphicsScene()
        scene.setBackgroundBrush(QBrush(QColor(BG_DARK)))
        yaxis = _CpuCoresYAxis()
        # Use specialized view
        super().__init__(vm, scene, yaxis, vertical_scroll=True, parent=parent)
        # Replace base view with specialized one
        self._view = _CpuCoresSectionView(scene, vm, parent=self)
        self.layout().itemAt(1).widget().setParent(None)
        self.layout().addWidget(self._view)

        self._seg_item  = _CpuCoresSegmentItem()
        self._mig_item  = _MigrationItem()
        self._flag_item = _FlagItem(total_h=NUM_CPUS * _CPU_ROW_H)
        scene.addItem(self._seg_item)
        scene.addItem(self._mig_item)
        scene.addItem(self._flag_item)

        self._view.segment_clicked.connect(self.segment_clicked)
        vm.visibility_changed.connect(self._on_visibility_changed)
        vm.flags_changed.connect(self._on_flags_changed)

        fixed_h = int(min(NUM_CPUS, 4) * _CPU_ROW_H * _Y_SCALE) + 20
        self.setMinimumHeight(fixed_h)
        self.setMaximumHeight(fixed_h)

    def load_trace(self, td: TraceData) -> None:
        self._n_cpus = max(NUM_CPUS, max((s.core_id + 1 for s in td.segments
                                          if s.is_cpu_row), default=NUM_CPUS))
        self._yaxis.set_n_cpus(self._n_cpus)
        self._view.set_n_cpus(self._n_cpus)
        self._flag_item._total_h = self._n_cpus * _CPU_ROW_H
        scene_h = self._n_cpus * _CPU_ROW_H
        self._seg_item.set_data(td.segments, td.total_duration, self._n_cpus)
        self._mig_item.set_data([], td.total_duration, self._n_cpus)
        self._flag_item.set_data([], td.total_duration)
        if self._view is not None and self._view.scene() is not None:
            self._view.scene().setSceneRect(QRectF(0, 0, td.total_duration * 1.02, scene_h))
        # Fix the section height to the actual CPU count (instead of a
        # minimum-only height) so QSplitter does not stretch this section
        # to fill unused vertical space when other sections are absent.
        fixed_h = int(min(self._n_cpus, 4) * _CPU_ROW_H * _Y_SCALE) + 20
        self.setMinimumHeight(fixed_h)
        self.setMaximumHeight(fixed_h)
        super().load_trace(td)

    def update_live_trace(self, td: TraceData) -> None:
        """Refresh CPU-core segment data for a live tick without resetting zoom/scroll."""
        self._n_cpus = max(NUM_CPUS, max((s.core_id + 1 for s in td.segments
                                          if s.is_cpu_row), default=NUM_CPUS))
        self._yaxis.set_n_cpus(self._n_cpus)
        self._view.set_n_cpus(self._n_cpus)
        self._flag_item._total_h = self._n_cpus * _CPU_ROW_H
        scene_h = self._n_cpus * _CPU_ROW_H
        self._seg_item.set_data(td.segments, td.total_duration, self._n_cpus)
        self._mig_item.set_data([], td.total_duration, self._n_cpus)
        self._flag_item.set_data([], td.total_duration)
        if self._view is not None and self._view.scene() is not None:
            self._view.scene().setSceneRect(QRectF(0, 0, td.total_duration * 1.02, scene_h))
        fixed_h = int(min(self._n_cpus, 4) * _CPU_ROW_H * _Y_SCALE) + 20
        self.setMinimumHeight(fixed_h)
        self.setMaximumHeight(fixed_h)
        super().update_live_trace(td)

    def _on_visibility_changed(self) -> None:
        td = self._vm.trace_data
        if td is None:
            return
        visible  = self._vm.visible_threads
        filtered = [s for s in td.segments
                    if not s.is_cpu_row or s.thread_idx in visible]
        self._seg_item.set_data(filtered, td.total_duration, self._n_cpus)
        show_mig = self._vm.show_migrations
        self._mig_item.set_data(
            td.migration_events if show_mig else [],
            td.total_duration, self._n_cpus)

    def _on_flags_changed(self) -> None:
        td = self._vm.trace_data
        if td is None:
            return
        self._flag_item.set_data(self._vm.flags, td.total_duration)


# ─────────────────────────────────────────────────────────────────────────────
# CPU Load Section
# ─────────────────────────────────────────────────────────────────────────────

class _CpuLoadYAxis(_SectionYAxis):
    """Left panel for CPU Load: header, legend, and 0%-100% scale."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self._n_cpus: int = NUM_CPUS   # updated by CpuLoadSection.load_trace

    def set_n_cpus(self, n: int) -> None:
        self._n_cpus = n
        self.update()

    def paintEvent(self, event) -> None:
        p = QPainter(self)
        p.fillRect(self.rect(), QColor(BG_PANEL))
        font_hdr = QFont('monospace', 8)
        font_hdr.setBold(True)
        font_lbl = QFont('monospace', 8)
        font_pct = QFont('monospace', 7)
        fm_hdr   = QFontMetrics(font_hdr)
        fm_lbl   = QFontMetrics(font_lbl)
        fm_pct   = QFontMetrics(font_pct)

        p.setFont(font_hdr)
        p.setPen(QColor(GOLD))
        p.drawText(4, fm_hdr.height() + 2, '> CPU Load')

        legend_top = fm_hdr.height() + 8
        for i in range(self._n_cpus):
            ly      = legend_top + i * (fm_lbl.height() + 3)
            sq_size = fm_lbl.height() - 2
            p.fillRect(QRectF(10, ly, sq_size, sq_size).toRect(),
                       QColor(CPU_COLORS[i % len(CPU_COLORS)]))
            p.setFont(font_lbl)
            p.setPen(QColor(CPU_COLORS[i % len(CPU_COLORS)]))
            p.drawText(10 + sq_size + 4, ly + fm_lbl.height() - 2, f'CPU {i}')

        # Percentage scale — uses the exact same scene-space formula as the
        # right-side load curves so that ticks and curves are always aligned.
        p.setFont(font_pct)
        for pct in range(0, 101, 10):
            scene_y = _LOAD_MARGIN_SU + (1.0 - pct / 100.0) * _LOAD_CHART_SU
            py = int(scene_y * _Y_SCALE)
            lbl = f'{pct}%'
            r = QRectF(self.width() - 38, py - fm_pct.height() // 2,
                       36, fm_pct.height())
            p.setPen(QColor(GOLD if pct in (0, 100) else TEXT_COLOR))
            p.drawText(r.toRect(), Qt.AlignRight | Qt.AlignVCenter, lbl)

        p.setPen(QPen(QColor(SEP_COLOR)))
        p.drawLine(self.width() - 1, 0, self.width() - 1, self.height())


class _CpuLoadItem(QGraphicsItem):
    def __init__(self, parent=None):
        super().__init__(parent)
        self._pic  = QPicture()
        self._rect = QRectF(0, 0, 1, _LOAD_H_SU)

    def set_data(self, cpu_load_events: list, dur: float,
                 n_cpus: int = NUM_CPUS) -> None:
        self._rect = QRectF(0, 0, dur * 1.02, _LOAD_H_SU)
        self._pic  = QPicture()
        p = QPainter(self._pic)
        p.setRenderHint(QPainter.Antialiasing, True)

        def _ly(pct: float) -> float:
            return _LOAD_MARGIN_SU + (1.0 - pct / 100.0) * _LOAD_CHART_SU

        pen_grid = QPen(QColor(GRID_COLOR))
        pen_grid.setWidthF(0.0)
        pen_grid.setStyle(Qt.DashLine)
        p.setPen(pen_grid)
        for pct in (25, 50, 75):
            y_grid = _ly(pct)
            p.drawLine(QPointF(0, y_grid), QPointF(dur * 1.02, y_grid))

        for cpu_id in range(n_cpus):
            pts = [(ts, ld) for ts, cid, ld in cpu_load_events if cid == cpu_id]
            if not pts:
                continue
            color = QColor(CPU_COLORS[cpu_id % len(CPU_COLORS)])
            poly  = QPolygonF()
            poly.append(QPointF(pts[0][0], _ly(0.0)))
            for ts, ld in pts:
                poly.append(QPointF(ts, _ly(ld)))
            poly.append(QPointF(pts[-1][0], _ly(0.0)))
            fill = QColor(color)
            fill.setAlpha(60)
            p.setBrush(QBrush(fill))
            p.setPen(QPen(Qt.NoPen))
            p.drawPolygon(poly)
            pen = QPen(color)
            pen.setWidthF(0.0)
            p.setPen(pen)
            p.setBrush(Qt.NoBrush)
            for i in range(len(pts) - 1):
                p.drawLine(QPointF(pts[i][0],   _ly(pts[i][1])),
                           QPointF(pts[i+1][0], _ly(pts[i+1][1])))
        p.end()
        self.update()

    def boundingRect(self) -> QRectF:
        return self._rect

    def paint(self, painter, option, widget=None) -> None:
        painter.drawPicture(QPointF(0, 0), self._pic)


class CpuLoadSection(_TimelineSection):
    """CPU Load section — shaded polygon load curves with 0-100% scale."""

    def __init__(self, vm: TimelineViewModel, parent=None):
        scene = QGraphicsScene()
        scene.setBackgroundBrush(QBrush(QColor(BG_HEADER)))
        self._yaxis_load = _CpuLoadYAxis()
        super().__init__(vm, scene, self._yaxis_load, vertical_scroll=False, parent=parent)
        self._load_item = _CpuLoadItem()
        scene.addItem(self._load_item)
        self.setFixedHeight(int(_LOAD_H_SU * _Y_SCALE) + 4)

    def load_trace(self, td: TraceData) -> None:
        # Derive actual CPU count from the trace (same floor logic as CpuCoresSection)
        n_cpus = max(NUM_CPUS, max(
            (cid + 1 for _, cid, _ in td.cpu_load_events), default=NUM_CPUS))
        self._yaxis_load.set_n_cpus(n_cpus)
        self._load_item.set_data(td.cpu_load_events, td.total_duration, n_cpus)
        if self._view is not None and self._view.scene() is not None:
            self._view.scene().setSceneRect(QRectF(0, 0, td.total_duration * 1.02, _LOAD_H_SU))
        super().load_trace(td)

    def update_live_trace(self, td: TraceData) -> None:
        """Refresh load-curve data for a live tick without resetting zoom/scroll."""
        n_cpus = max(NUM_CPUS, max(
            (cid + 1 for _, cid, _ in td.cpu_load_events), default=NUM_CPUS))
        self._yaxis_load.set_n_cpus(n_cpus)
        self._load_item.set_data(td.cpu_load_events, td.total_duration, n_cpus)
        if self._view is not None and self._view.scene() is not None:
            self._view.scene().setSceneRect(QRectF(0, 0, td.total_duration * 1.02, _LOAD_H_SU))
        super().update_live_trace(td)


# ─────────────────────────────────────────────────────────────────────────────
# CPU Frequency Section
# ─────────────────────────────────────────────────────────────────────────────

class _CpuFreqYAxis(_SectionYAxis):
    def paintEvent(self, event) -> None:
        p = QPainter(self)
        p.fillRect(self.rect(), QColor(BG_PANEL))
        font_hdr = QFont('monospace', 8)
        font_hdr.setBold(True)
        font_lbl = QFont('monospace', 8)
        fm_hdr   = QFontMetrics(font_hdr)
        fm_lbl   = QFontMetrics(font_lbl)
        p.setFont(font_hdr)
        p.setPen(QColor(GOLD))
        p.drawText(4, fm_hdr.height() + 2, '> CPU Freq')
        p.setFont(font_lbl)
        p.setPen(QColor(DIM_COLOR))
        p.drawText(10, fm_hdr.height() + fm_lbl.height() + 6, '(future use)')
        p.setPen(QPen(QColor(SEP_COLOR)))
        p.drawLine(self.width() - 1, 0, self.width() - 1, self.height())


class CpuFreqSection(_TimelineSection):
    """CPU Frequency section — placeholder for future frequency data."""

    def __init__(self, vm: TimelineViewModel, parent=None):
        scene = QGraphicsScene()
        scene.setBackgroundBrush(QBrush(QColor(BG_ROW_B)))
        yaxis = _CpuFreqYAxis()
        super().__init__(vm, scene, yaxis, vertical_scroll=False, parent=parent)
        self.setFixedHeight(int(_FREQ_H_SU * _Y_SCALE) + 4)

    def load_trace(self, td: TraceData) -> None:
        if self._view is not None and self._view.scene() is not None:
            self._view.scene().setSceneRect(QRectF(0, 0, td.total_duration * 1.02, _FREQ_H_SU))
        super().load_trace(td)

    def update_live_trace(self, td: TraceData) -> None:
        """Refresh freq-section scene bounds for a live tick."""
        if self._view is not None and self._view.scene() is not None:
            self._view.scene().setSceneRect(QRectF(0, 0, td.total_duration * 1.02, _FREQ_H_SU))
        super().update_live_trace(td)


# ─────────────────────────────────────────────────────────────────────────────
# Range Selection Section
# ─────────────────────────────────────────────────────────────────────────────

class _RangeSelectionYAxis(_SectionYAxis):
    def paintEvent(self, event) -> None:
        p = QPainter(self)
        p.fillRect(self.rect(), QColor(BG_PANEL))
        font_hdr = QFont('monospace', 8)
        font_hdr.setBold(True)
        font_lbl = QFont('monospace', 8)
        fm_hdr   = QFontMetrics(font_hdr)
        fm_lbl   = QFontMetrics(font_lbl)
        p.setFont(font_hdr)
        p.setPen(QColor(GOLD))
        p.drawText(4, fm_hdr.height() + 2, '> Selection')
        p.setFont(font_lbl)
        p.setPen(QColor(DIM_COLOR))
        p.drawText(10, fm_hdr.height() + fm_lbl.height() + 6, 'Click to set')
        p.drawText(10, fm_hdr.height() + fm_lbl.height() * 2 + 10, 'start / end')
        p.setPen(QPen(QColor(SEP_COLOR)))
        p.drawLine(self.width() - 1, 0, self.width() - 1, self.height())


class _SelectionItem(QGraphicsItem):
    """
    Draws the selection range: fill, start/end lines, preview line, summary text.
    Matches the legacy SelectionRangeItem exactly.
    """

    def __init__(self, parent=None):
        super().__init__(parent)
        self._start_t:   Optional[float] = None
        self._end_t:     Optional[float] = None
        self._preview_t: Optional[float] = None
        self._summary:   List[str]       = []
        self._dur        = 1.0
        self._rect       = QRectF(0, 0, 1, _SEL_H_SU)

    def set_state(self, start_t, end_t, preview_t, dur, td=None, visible=None) -> None:
        self._start_t   = start_t
        self._end_t     = end_t
        self._preview_t = preview_t
        self._dur       = dur
        self._rect      = QRectF(0, 0, dur * 1.02, _SEL_H_SU)
        if start_t is not None and end_t is not None and td is not None:
            self._summary = _compute_range_summary(start_t, end_t, td, visible)
        else:
            self._summary = []
        self.update()

    def clear(self, dur: float) -> None:
        self._start_t   = None
        self._end_t     = None
        self._preview_t = None
        self._summary   = []
        self._dur       = dur
        self._rect      = QRectF(0, 0, dur * 1.02, _SEL_H_SU)
        self.update()

    def boundingRect(self) -> QRectF:
        return self._rect

    def paint(self, painter, option, widget=None) -> None:
        # Range fill
        if self._start_t is not None and self._end_t is not None:
            fill = QColor(_SEL_FILL)
            fill.setAlpha(_SEL_ALPHA)
            painter.fillRect(
                QRectF(self._start_t, 0.0,
                       self._end_t - self._start_t, _SEL_H_SU), fill)

        # Start line
        if self._start_t is not None:
            pen = QPen(QColor(_SEL_LINE_COLOR))
            pen.setWidthF(0.0)
            painter.setPen(pen)
            painter.drawLine(QPointF(self._start_t, 0.0),
                             QPointF(self._start_t, _SEL_H_SU))

        # End line
        if self._end_t is not None:
            pen = QPen(QColor(_SEL_LINE_COLOR))
            pen.setWidthF(0.0)
            painter.setPen(pen)
            painter.drawLine(QPointF(self._end_t, 0.0),
                             QPointF(self._end_t, _SEL_H_SU))

        # Preview line — only when start is set but end is not
        if self._preview_t is not None and self._end_t is None:
            color = QColor(_PREV_LINE_COLOR)
            color.setAlpha(_PREV_LINE_ALPHA)
            pen = QPen(color)
            pen.setWidthF(0.0)
            pen.setStyle(Qt.DashLine)
            painter.setPen(pen)
            painter.drawLine(QPointF(self._preview_t, 0.0),
                             QPointF(self._preview_t, _SEL_H_SU))

        if self._summary:
            painter.save()
            painter.setWorldMatrixEnabled(False)
            font   = QFont('monospace', 8)
            painter.setFont(font)
            fm     = QFontMetrics(font)
            line_h = fm.height() + 3
            pad    = 8
            dev_w  = painter.device().width() if painter.device() else 2000
            painter.fillRect(QRectF(0, 2, dev_w, len(self._summary) * line_h + pad * 2),
                             QColor('#0d1a0d'))
            for i, line in enumerate(self._summary):
                y = pad + (i + 1) * line_h
                if i == 0:
                    painter.setPen(QColor(GOLD))
                    f2 = QFont('monospace', 8)
                    f2.setBold(True)
                    painter.setFont(f2)
                else:
                    painter.setPen(QColor(TEXT_COLOR))
                    painter.setFont(font)
                painter.drawText(pad, y, line)
            painter.restore()


class RangeSelectionSection(_TimelineSection):
    """
    Range Selection section — two-click range summary panel.

    Connects to vm.selection_changed and vm.preview_changed to update
    the _SelectionItem in real time.  No local state copies.
    """

    def __init__(self, vm: TimelineViewModel, parent=None):
        scene = QGraphicsScene()
        scene.setBackgroundBrush(QBrush(QColor('#0d1a0d')))
        yaxis = _RangeSelectionYAxis()
        super().__init__(vm, scene, yaxis, vertical_scroll=False, parent=parent)

        self._sel_item = _SelectionItem()
        scene.addItem(self._sel_item)

        # Connect to ViewModel SSoT signals
        vm.selection_changed.connect(self._on_selection_changed)
        vm.preview_changed.connect(self._on_preview_changed)

        self.setMinimumHeight(int(_SEL_H_SU * _Y_SCALE) + 4)

    def load_trace(self, td: TraceData) -> None:
        self._sel_item.clear(td.total_duration)
        if self._view is not None and self._view.scene() is not None:
            self._view.scene().setSceneRect(QRectF(0, 0, td.total_duration * 1.02, _SEL_H_SU))
        super().load_trace(td)

    def _on_selection_changed(self, start_t, end_t) -> None:
        td = self._vm.trace_data
        self._sel_item.set_state(
            start_t, end_t, None,
            td.total_duration if td else 1.0,
            td, self._vm.visible_threads)

    def _on_preview_changed(self, preview_t) -> None:
        td = self._vm.trace_data
        self._sel_item.set_state(
            self._vm.sel_start, self._vm.sel_end, preview_t,
            td.total_duration if td else 1.0,
            td, self._vm.visible_threads)


# ─────────────────────────────────────────────────────────────────────────────
# Top time-axis ruler
# ─────────────────────────────────────────────────────────────────────────────

class _TimeAxisWidget(QWidget):
    """
    Top ruler strip (44 px) — redraws on viewport change.

    Draws three layers:
      Layer 1 (y  1..12)  Selection flag icons (start, end, preview)
      Layer 2 (y 25..30)  Tick marks
      Layer 3 (y 30..43)  Tick labels
    """

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setFixedHeight(44)
        self._t_start:    float           = 0.0
        self._t_end:      float           = 1.0
        self._flags:      List[float]     = []
        self._sel_start:  Optional[float] = None
        self._sel_end:    Optional[float] = None
        self._sel_preview: Optional[float] = None

    def set_range(self, t_start: float, t_end: float) -> None:
        self._t_start = t_start
        self._t_end   = t_end
        self.update()

    def set_flags(self, flags: List[float]) -> None:
        self._flags = flags
        self.update()

    def set_selection(self, start_t: Optional[float],
                      end_t: Optional[float],
                      preview_t: Optional[float] = None) -> None:
        """Update selection flag icons on the ruler."""
        self._sel_start   = start_t
        self._sel_end     = end_t
        self._sel_preview = preview_t
        self.update()

    def _t_to_x(self, t: float) -> int:
        t_range = self._t_end - self._t_start
        if t_range <= 0:
            return 0
        return int((t - self._t_start) / t_range * self.width())

    def _draw_flag_icon(self, p: QPainter, x: int, color: QColor) -> None:
        """Draw a flag icon (vertical line + filled triangle) at pixel x."""
        pen = QPen(color)
        pen.setWidth(1)
        p.setPen(pen)
        p.drawLine(x, 1, x, 12)
        p.setBrush(QBrush(color))
        p.setPen(QPen(Qt.NoPen))
        p.drawPolygon(QPolygonF([
            QPointF(x,     1.0),
            QPointF(x + 9, 4.5),
            QPointF(x,     8.0),
        ]))

    def paintEvent(self, event) -> None:
        p = QPainter(self)
        p.fillRect(self.rect(), QColor(BG_PANEL))
        t_range = self._t_end - self._t_start
        w = self.width()
        h = self.height()

        if t_range > 0:
            # Layer 3: tick marks + labels
            ticks = _nice_ticks(self._t_start, self._t_end,
                                max_ticks=max(4, w // 80))
            font = QFont('monospace', 7)
            p.setFont(font)
            fm = QFontMetrics(font)
            for t in ticks:
                x = int((t - self._t_start) / t_range * w)
                if x < 0 or x > w:
                    continue
                p.setPen(QColor(DIM_COLOR))
                p.drawLine(x, 25, x, 30)
                label = _fmt_tick(t, t_range)
                lw    = fm.horizontalAdvance(label)
                lx    = max(0, min(x - lw // 2, w - lw))
                p.setPen(QColor(TEXT_COLOR))
                p.drawText(lx, h - 6, label)

            # Layer 1: selection flag icons (start, end, preview)
            if self._sel_start is not None:
                x = self._t_to_x(self._sel_start)
                if -10 <= x <= w + 10:
                    self._draw_flag_icon(p, x, QColor(_SEL_LINE_COLOR))
            if self._sel_end is not None:
                x = self._t_to_x(self._sel_end)
                if -10 <= x <= w + 10:
                    self._draw_flag_icon(p, x, QColor(_SEL_LINE_COLOR))
            if self._sel_preview is not None and self._sel_end is None:
                x = self._t_to_x(self._sel_preview)
                if -10 <= x <= w + 10:
                    color = QColor(_PREV_LINE_COLOR)
                    color.setAlpha(_PREV_LINE_ALPHA)
                    self._draw_flag_icon(p, x, color)

        p.setPen(QPen(QColor(SEP_COLOR)))
        p.drawLine(0, h - 1, w, h - 1)


# ─────────────────────────────────────────────────────────────────────────────
# Public TimelineCanvas widget
# ─────────────────────────────────────────────────────────────────────────────

class TimelineCanvas(QWidget):
    """
    Dynamic Multi-Section Timeline Canvas.

    Layout:
      ┌──────────────────────────────────────────────────────────────┐
      │  [_SIDEBAR_W px spacer]  │  _TimeAxisWidget (ruler, 44 px)  │
      ├──────────────────────────┼──────────────────────────────────┤
      │  QSplitter (Vertical)                                        │
      │  ├── CpuCoresSection     (independently vertically scrollable)│
      │  ├── CpuLoadSection      (fixed height)                      │
      │  ├── CpuFreqSection      (fixed height)                      │
      │  └── RangeSelectionSection (fixed height)                    │
      └──────────────────────────────────────────────────────────────┘

    All sections share the same TimelineViewModel for horizontal sync.
    """

    PANEL_ID = 'panel.timeline'

    segment_selected = Signal(object)
    x_range_changed  = Signal(float, float)

    def __init__(self, vm: TimelineViewModel, ts_vm=None, ts_sm=None,
                 mode: str = 'post_process', parent=None):
        super().__init__(parent)
        self._vm    = vm
        self._ts_vm = ts_vm   # ThreadStateViewModel (may be None if not provided)
        self._mode  = mode

        # ── Sections ──────────────────────────────────────────────────────────
        self._cores_section = CpuCoresSection(vm, self)
        self._load_section  = CpuLoadSection(vm, self)
        self._freq_section  = CpuFreqSection(vm, self)

        # Thread State Canvas — nested as a synchronized vertical section.
        # Instantiated only when ts_vm and ts_sm are provided.
        self._thread_state_section = None
        if ts_vm is not None and ts_sm is not None:
            from core.presentation.screens.components.thread_state_canvas import ThreadStateCanvas
            self._thread_state_section = ThreadStateCanvas(ts_vm, ts_sm, self)

        # RangeSelectionSection: omitted in live mode to eliminate the CPU
        # overhead of computing range statistics on every streaming tick.
        self._sel_section = None
        if mode == 'post_process':
            self._sel_section = RangeSelectionSection(vm, self)

        # ── Ruler ─────────────────────────────────────────────────────────────
        self._ruler = _TimeAxisWidget(self)

        # ── Top row: sidebar spacer + ruler ───────────────────────────────────
        top_row = QWidget(self)
        top_row.setFixedHeight(44)
        top_hl  = QHBoxLayout(top_row)
        top_hl.setContentsMargins(0, 0, 0, 0)
        top_hl.setSpacing(0)
        spacer = QWidget()
        spacer.setFixedWidth(_SIDEBAR_W)
        spacer.setStyleSheet(f'background: {BG_PANEL};')
        top_hl.addWidget(spacer)
        top_hl.addWidget(self._ruler)

        # ── Vertical splitter: all sections ───────────────────────────────────
        # Order: CPU Cores → Thread States → CPU Load → CPU Freq → Selection
        self._splitter = QSplitter(Qt.Vertical, self)
        self._splitter.addWidget(self._cores_section)
        if self._thread_state_section is not None:
            self._splitter.addWidget(self._thread_state_section)
        self._splitter.addWidget(self._load_section)
        self._splitter.addWidget(self._freq_section)
        if self._sel_section is not None:
            self._splitter.addWidget(self._sel_section)
        else:
            # Live mode: all sections above have fixed/capped heights, so an
            # expanding filler absorbs leftover space instead of QSplitter
            # stretching a capped section (which distorts the whole layout).
            filler = QWidget()
            filler.setStyleSheet(f'background: {BG_DARK};')
            filler.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)
            self._splitter.addWidget(filler)
            self._splitter.setStretchFactor(self._splitter.count() - 1, 1)
        self._splitter.setHandleWidth(4)
        self._splitter.setStyleSheet(
            f'QSplitter::handle {{ background: {SEP_COLOR}; }}')

        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)
        outer.addWidget(top_row)
        outer.addWidget(self._splitter)

        # ── Signal wiring ─────────────────────────────────────────────────────
        self._cores_section.segment_clicked.connect(self._on_segment_clicked)
        vm.viewport_changed.connect(self._on_viewport_changed)
        vm.flags_changed.connect(self._on_flags_changed)
        vm.selection_changed.connect(self._on_selection_changed_ruler)
        vm.preview_changed.connect(self._on_preview_changed_ruler)

        # ── Horizontally synchronize Thread-State viewport ────────────────────
        # Forward the visible time bounds directly to ts_vm.  The thread-state
        # canvas computes scale_x and offset_x dynamically on every paintGL()
        # call using its actual current widget width, so no stale-width
        # calculations are needed here.
        if ts_vm is not None and self._thread_state_section is not None:
            vm.viewport_changed.connect(ts_vm.set_viewport)

    # ── Data loading ──────────────────────────────────────────────────────────

    def load_trace(self, td: TraceData) -> None:
        self._cores_section.load_trace(td)
        self._load_section.load_trace(td)
        self._freq_section.load_trace(td)
        if self._sel_section is not None:
            self._sel_section.load_trace(td)
        self._ruler.set_range(0.0, td.total_duration)

    def update_live_trace(self, td: TraceData) -> None:
        """
        Refresh trace data for a live-mode poll tick without resetting the
        viewport (zoom/scroll/ruler).  load_trace() remains the entry point
        for the first trace_initialized snapshot only.
        """
        self._cores_section.update_live_trace(td)
        self._load_section.update_live_trace(td)
        self._freq_section.update_live_trace(td)
        if self._sel_section is not None:
            self._sel_section.load_trace(td)
        self._ruler.set_range(self._vm.t_start, self._vm.t_end)

    def load_thread_state_complete(self) -> None:
        """
        Called once the background ThreadStateWorker finishes parsing.

        Triggers the thread-picker combo rebuild and pushes the current
        visible time bounds so the thread-state lanes are immediately
        aligned with the CPU timeline on the first paint.
        """
        if self._thread_state_section is None or self._ts_vm is None:
            return
        self._thread_state_section.load_complete()
        # Push current time bounds; the canvas resolves pixel scale on-the-fly
        self._ts_vm.set_viewport(self._vm.t_start, self._vm.t_end)

    # ── Viewport sync ─────────────────────────────────────────────────────────

    def _on_viewport_changed(self, t_start: float, t_end: float) -> None:
        self._ruler.set_range(t_start, t_end)
        self.x_range_changed.emit(t_start, t_end)

    # ── Segment selection ─────────────────────────────────────────────────────

    def _on_segment_clicked(self, seg) -> None:
        self._vm.select_segment(seg)
        self.segment_selected.emit(seg)

    # ── Flag markers ──────────────────────────────────────────────────────────

    def _on_flags_changed(self) -> None:
        self._ruler.set_flags(self._vm.flags)

    # ── Selection ruler sync ──────────────────────────────────────────────────

    def _on_selection_changed_ruler(self, start_t, end_t) -> None:
        self._ruler.set_selection(start_t, end_t, None)

    def _on_preview_changed_ruler(self, preview_t) -> None:
        self._ruler.set_selection(
            self._vm.sel_start, self._vm.sel_end, preview_t)

    # ── Navigation API ────────────────────────────────────────────────────────

    def zoom_in(self)       -> None: self._vm.zoom_in()
    def zoom_out(self)      -> None: self._vm.zoom_out()
    def pan_left(self)      -> None: self._vm.pan_left()
    def pan_right(self)     -> None: self._vm.pan_right()
    def fit(self)           -> None: self._vm.fit()
    def jump_to_start(self) -> None: self._vm.jump_to_start()
    def jump_to_end(self)   -> None: self._vm.jump_to_end()

    def set_show_migrations(self, show: bool) -> None:
        self._vm.set_show_migrations(show)
        self._cores_section._on_visibility_changed()

    def clear_flags(self) -> None:
        """Clear selection range (toolbar Clear Flags action)."""
        self._vm.clear_selection()
