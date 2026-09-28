# SPDX-License-Identifier: Apache-2.0

"""
@file thread_state_canvas.py
@brief High-density thread state timeline canvas with semantic zoom LOD.

Renders per-thread state lanes (RUNNING / READY / BLOCKED) as a synchronized
section inside the main CPU timeline dashboard, sharing the same horizontal
time axis and following the same visual conventions as CPU Cores, CPU Load,
and CPU Freq sections.

Layout:
  ┌──────────────────────────────────────────────────────────────────────┐
  │  Thread States: [combo0] [combo1] … [combo9]   ← _ThreadPickerBar   │
  ├──────────────────────────────────────────────────────────────────────┤
  │  _ThreadStatesYAxis  │  _LaneCanvas (QOpenGLWidget)                  │
  │  > Thread States     │  ══ RUNNING ══│═ BLOCKED ═│═ READY ═          │
  │  thread_name         │  ═ BLOCKED ═ │══ RUNNING ══│                  │
  │  …                   │  …                                            │
  └──────────────────────────────────────────────────────────────────────┘

Key design properties:
  1. Consistent section styling
     Left sidebar draws '> Thread States' header (bold gold) and thread
     name labels, matching _CpuCoresYAxis and _CpuLoadYAxis exactly.

  2. State name labels on blocks
     When a block is wider than 50px, its state name (RUNNING / READY /
     BLOCKED) is drawn centered on the block in high-contrast dark text.

  3. Semantic Zoom / Level of Detail (LOD)
     Overview Mode  (visible window > 100 ms): empty tracks only.
     Detail Mode    (visible window ≤ 100 ms): full state blocks + labels.

  4. Slot-based lane management
     Exactly MAX_SLOTS (10) lanes shown at any time.  Each slot maps to a
     TID via ThreadStateViewModel.active_slots.  Swapping a slot via the
     thread-picker replaces only that lane.

  5. Synchronized viewport
     set_viewport(t_start, t_end) is called by the parent timeline canvas
     whenever the user zooms or pans.  scale_x and offset_x are computed
     dynamically inside paintGL() from the actual widget width, making the
     coordinate mapping immune to construction-time stale-width bugs.

  6. Pixel culling
     Segments narrower than 0.5 logical pixels are skipped entirely.
"""

from __future__ import annotations

import bisect
from typing import Dict, List, Optional, Tuple

from PySide6.QtCore    import Qt, QRect
from PySide6.QtGui     import QColor, QFont, QFontMetrics, QPainter, QPen
from PySide6.QtWidgets import (
    QWidget, QVBoxLayout, QHBoxLayout, QLabel, QComboBox,
    QSizePolicy, QFrame,
)
from PySide6.QtOpenGLWidgets import QOpenGLWidget

from core.domain.models.thread_state import (
    STATE_BLOCKED, STATE_READY, STATE_RUNNING,
    STATE_SLEEPING, STATE_PENDING, STATE_SUSPENDED, STATE_DEAD,
)
from core.presentation.themes.dark_theme import (
    BG_DARK, BG_PANEL, SEP_COLOR, TEXT_COLOR, DIM_COLOR, GOLD,
)
from core.presentation.viewmodels.thread_state_viewmodel import (
    ThreadStateViewModel, MAX_SLOTS,
)

# ── Visual constants ──────────────────────────────────────────────────────────
LANE_H:   int   = 16    # Lane height in logical pixels
LANE_GAP: int   = 2     # Gap between lanes
SEP_H:    int   = 1     # Horizontal separator line height
MIN_PX:   float = 0.5   # Minimum segment width to draw (culling threshold)

# ── Shared row geometry ───────────────────────────────────────────────────────
# These constants are the single source of truth for vertical positioning.
# Both _ThreadStatesYAxis (left sidebar) and _LaneCanvas (right canvas) use
# the same origin and row height, guaranteeing pixel-perfect alignment.
THREAD_HEADER_H:    int = 22   # Height reserved for '> Thread States' header
THREAD_LANE_ORIGIN: int = THREAD_HEADER_H   # Y of the first lane / first label
THREAD_ROW_H:       int = LANE_H + LANE_GAP + SEP_H   # 19 px per row

# State block colors — consistent with the rest of the dark theme
COLOR_RUNNING   = '#3fb950'   # Vibrant green  — executing on CPU
COLOR_READY     = '#9ec820'   # Yellow-green   — in ready queue / preempted
COLOR_BLOCKED   = '#58a6ff'   # Soft blue      — generic block (backward compat)
COLOR_SLEEPING  = '#1f6feb'   # Royal blue     — timed sleep (k_sleep_enter)
COLOR_PENDING   = '#f0883e'   # Orange         — blocked on mutex/semaphore
COLOR_SUSPENDED = '#a371f7'   # Purple         — k_thread_suspend()
COLOR_DEAD      = '#8b949e'   # Neutral grey   — aborted / terminated
COLOR_TRACK     = '#1a1e26'   # Empty track background (Overview Mode)

_STATE_COLORS = {
    STATE_RUNNING:   QColor(COLOR_RUNNING),
    STATE_READY:     QColor(COLOR_READY),
    STATE_BLOCKED:   QColor(COLOR_BLOCKED),
    STATE_SLEEPING:  QColor(COLOR_SLEEPING),
    STATE_PENDING:   QColor(COLOR_PENDING),
    STATE_SUSPENDED: QColor(COLOR_SUSPENDED),
    STATE_DEAD:      QColor(COLOR_DEAD),
}

# State name labels drawn on blocks (high-contrast dark text on pastel colors)
_STATE_LABELS = {
    STATE_RUNNING:   'RUNNING',
    STATE_READY:     'READY',
    STATE_BLOCKED:   'BLOCKED',
    STATE_SLEEPING:  'SLEEPING',
    STATE_PENDING:   'PENDING',
    STATE_SUSPENDED: 'SUSPENDED',
    STATE_DEAD:      'DEAD',
}


# Cause-to-short-label mapping for non-RUNNING state blocks.
# Used to render "PENDING (semaphore)" instead of just "PENDING".
_CAUSE_SHORT: Dict[str, str] = {
    'semaphore_take_blocking': 'semaphore',
    'mutex_lock_blocking':     'mutex',
    'thread_sched_pend':       'sched_pend',
    'implicit_block':          'implicit',
    'k_sleep_enter':           'k_sleep',
    'thread_sched_ready':      'woken',
    'preempted':               'preempted',
    'thread_suspend':          'suspended',
    'thread_abort':            'aborted',
    'thread_resume':           'resumed',
    'thread_switched_out':     'preempted',
}

# Sidebar width — must match _SIDEBAR_W in timeline_canvas.py so that the
# frozen left label panel aligns with CPU Cores and CPU Load sidebars.
_SIDEBAR_W = 155


# ── Frozen left sidebar ───────────────────────────────────────────────────────

class _ThreadStatesYAxis(QWidget):
    """
    Frozen left label panel for the Thread States section.

    Draws:
      - '> Thread States' section header (bold gold, matching CPU Cores style)
      - Active thread name labels aligned vertically with the right-hand lanes
    """

    def __init__(self, vm: ThreadStateViewModel, parent=None):
        super().__init__(parent)
        self._vm = vm
        self.setFixedWidth(_SIDEBAR_W)
        # Use Preferred vertical policy so the sidebar expands to the same
        # height as _LaneCanvas inside the QHBoxLayout, keeping labels aligned.
        self.setSizePolicy(QSizePolicy.Fixed, QSizePolicy.Preferred)
        self.setStyleSheet(f'background: {BG_PANEL};')
        vm.state_changed.connect(self.update)

    def paintEvent(self, event) -> None:
        p = QPainter(self)
        p.fillRect(self.rect(), QColor(BG_PANEL))

        font_hdr = QFont('monospace', 8)
        font_hdr.setBold(True)
        font_lbl = QFont('monospace', 8)
        fm_hdr   = QFontMetrics(font_hdr)

        # Section header — bold gold, matching '> CPU Cores' and '> CPU Load'
        p.setFont(font_hdr)
        p.setPen(QColor(GOLD))
        p.drawText(4, fm_hdr.height() + 2, '> Thread States')

        # Thread name labels — vertically aligned with the right-hand lanes.
        # THREAD_LANE_ORIGIN is the shared constant used by _LaneCanvas too,
        # guaranteeing pixel-perfect alignment with no drift.
        y = THREAD_LANE_ORIGIN
        for slot_idx, tid in enumerate(self._vm.active_slots):
            name = self._vm.thread_name(tid)
            p.setFont(font_lbl)
            p.setPen(QColor(TEXT_COLOR))
            p.drawText(
                QRect(4, y, _SIDEBAR_W - 8, LANE_H),
                Qt.AlignRight | Qt.AlignVCenter,
                name,
            )
            y += THREAD_ROW_H

        # Right-edge separator line (matches _SectionYAxis convention)
        p.setPen(QPen(QColor(SEP_COLOR)))
        p.drawLine(self.width() - 1, 0, self.width() - 1, self.height())


# ── OpenGL lane canvas ────────────────────────────────────────────────────────

class _LaneCanvas(QOpenGLWidget):
    """
    Inner OpenGL widget that paints all thread state lanes.

    Coordinate mapping (no LABEL_W offset — labels are on the frozen sidebar):
        pixel_x = seg.start_ts * scale_x + off_x
        pixel_w = (seg.end_ts - seg.start_ts) * scale_x

    LOD decision:
        if (t_end - t_start) > LOD_THRESHOLD_S → Overview Mode (no blocks)
        else                                   → Detail Mode  (draw blocks)
    """

    def __init__(self, vm: ThreadStateViewModel, sm, parent=None):
        super().__init__(parent)
        self._vm = vm
        self._sm = sm
        # Height = header + 10 rows + 4px bottom padding.
        # Use Preferred (not Fixed) so the canvas expands with the splitter
        # and stays the same height as _ThreadStatesYAxis in the QHBoxLayout.
        self.setMinimumHeight(THREAD_LANE_ORIGIN + MAX_SLOTS * THREAD_ROW_H + 4)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Preferred)
        self.setStyleSheet(f'background: {BG_DARK};')

        # ── Trace data and symbol resolver (optional) ─────────────────────
        # Set via set_trace_data() and set_resolver() after loading.
        # Used to annotate RUNNING blocks with the executing function name
        # and non-RUNNING blocks with the exact blocking cause.
        self._trace_data = None
        self._tid_to_idx: Dict[int, int] = {}   # tid → thread_idx
        self._cs_by_tidx: Dict[int, List] = {}  # tidx → [(ts, pc), ...]
        self._resolver    = None


    def set_trace_data(self, trace_data) -> None:
        """Attach TraceData for RUNNING function attribution.

        Builds a per-thread sorted callstack sample index from
        perf_cs_thread events (depth==0 only) for O(log N) lookup
        during draw.  Call once after the trace is loaded.
        """
        self._trace_data = trace_data
        # Map tid (32-bit) -> thread_idx for O(1) lookup during draw
        self._tid_to_idx = {
            (int(tid) & 0xFFFFFFFF): int(idx)
            for _, idx, tid in trace_data.events.get('perf_tid_map', [])
        }
        # Pre-build per-thread sorted callstack sample lists (depth==0 only)
        cs: Dict[int, List] = {}
        for ts, tidx, depth, pc in trace_data.thread_callstack_events:
            if depth == 0 and pc != 0:
                cs.setdefault(int(tidx), []).append((ts, int(pc)))
        for tidx in cs:
            cs[tidx].sort()
        self._cs_by_tidx = cs

    def set_resolver(self, resolver) -> None:
        """Attach an ELF symbol resolver for PC-to-function-name resolution.

        resolver must implement resolve(pc: int) -> str.
        Pass None to revert to raw hex PC display.
        """
        self._resolver = resolver

    def _get_running_func(self, tid: int, t_start: float, t_end: float) -> str:
        """Return the function name executing during [t_start, t_end] for tid.

        Uses binary search on the pre-built callstack sample index.
        Returns '' if no sample falls in the range or no data is available.
        """
        tidx = self._tid_to_idx.get(tid)
        if tidx is None:
            return ''
        samples = self._cs_by_tidx.get(tidx, [])
        if not samples:
            return ''
        # Binary search: find first sample with ts >= t_start
        lo = bisect.bisect_left(samples, (t_start,))
        if lo < len(samples) and samples[lo][0] <= t_end:
            pc = samples[lo][1]
            if self._resolver is not None and self._resolver.is_configured:
                resolved = self._resolver.resolve(pc)
                # Strip source location '  (file:line)' for block text brevity
                return resolved.split('  ')[0].strip() if '  ' in resolved else resolved
            return f'0x{pc:08x}'
        return ''

    # ── Painting ───────────────────────────────────────────────────────────────

    def paintGL(self) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing, False)
        p.fillRect(self.rect(), QColor(BG_DARK))

        vm = self._vm
        sm = vm.sm   # Resolve dynamically — always the active, rebound SM!
        W  = self.width()

        # ── Compute scale_x and offset_x dynamically from actual widget width ──
        # Labels are on the frozen sidebar, so the full width W is the timeline
        # drawing area.  No LABEL_W offset needed here.
        t_start = vm.t_start
        t_end   = vm.t_end
        scale_x = W / max(t_end - t_start, 1e-4)
        off_x   = -t_start * scale_x

        # ── LOD decision ──────────────────────────────────────────────────────
        overview_mode = vm.is_overview_lod(W)

        # ── Viewport time bounds (for binary-search culling) ──────────────────
        left_time  = t_start
        right_time = t_end

        # ── Draw lanes ────────────────────────────────────────────────────────
        # THREAD_LANE_ORIGIN is the shared constant used by _ThreadStatesYAxis,
        # guaranteeing pixel-perfect alignment with the left sidebar labels.
        y = THREAD_LANE_ORIGIN
        sep_pen = QPen(QColor(SEP_COLOR), SEP_H, Qt.SolidLine)

        for slot_idx, tid in enumerate(vm.active_slots):
            lane_top = y

            # A. Draw empty track background
            p.fillRect(0, lane_top, W, LANE_H, QColor(COLOR_TRACK))

            # B. Draw state blocks only in Detail Mode
            if not overview_mode:
                segments = sm.timelines.get(tid, [])
                if segments:
                    self._draw_segments(p, segments, lane_top, scale_x, off_x,
                                        left_time, right_time, W, tid)

            # C. Draw horizontal separator line below the lane
            sep_y = lane_top + LANE_H + LANE_GAP
            p.setPen(sep_pen)
            p.drawLine(0, sep_y, W, sep_y)

            y += THREAD_ROW_H

        # D. Overview Mode hint label
        if overview_mode:
            p.setPen(QColor(DIM_COLOR))
            p.setFont(QFont('monospace', 7))
            p.drawText(
                QRect(4, 4, W - 8, 14),
                Qt.AlignLeft | Qt.AlignVCenter,
                'Zoom in to < 100 ms to see thread state blocks',
            )

    def _draw_segments(
        self,
        p:          QPainter,
        segments:   list,
        lane_top:   int,
        scale_x:    float,
        off_x:      float,
        left_time:  float,
        right_time: float,
        W:          int,
        tid:        int = 0,
    ) -> None:
        """
        Draw visible state blocks for one lane using binary-search culling.

        Complexity: O(visible_segments) ≈ O(screen_width / min_segment_px)
        """
        # Binary-search: find first segment whose end_ts > left_time
        lo = bisect.bisect_left(
            segments, left_time,
            key=lambda s: s.end_ts if s.end_ts is not None else float('inf'),
        )

        lbl_font = QFont('sans-serif', 7)
        lbl_font.setBold(True)

        for i in range(lo, len(segments)):
            seg = segments[i]

            # Compute pixel coordinates (no LABEL_W offset — full width is timeline)
            x0 = seg.start_ts * scale_x + off_x
            if x0 > W:
                break   # Beyond right edge — stop

            end_ts = seg.end_ts if seg.end_ts is not None else right_time
            x1 = end_ts * scale_x + off_x
            w  = x1 - x0

            # Pixel culling: skip sub-pixel segments
            if w < MIN_PX:
                continue

            # Clamp to canvas bounds
            draw_x = max(int(x0), 0)
            draw_w = max(1, int(x1) - draw_x)

            # Draw colored state block
            color = _STATE_COLORS.get(seg.state, QColor(COLOR_TRACK))
            p.fillRect(draw_x, lane_top, draw_w, LANE_H, color)

            # Draw state name label on the block when it is wide enough to read.
            # When draw_w > 80 and data is available, show a detailed label:
            #   RUNNING  -> RUNNING (func_name)  or  RUNNING (0xPC)
            #   PENDING  -> PENDING (semaphore)  or  PENDING (mutex)
            #   SLEEPING -> SLEEPING (k_sleep)
            #   READY    -> READY (woken)  or  READY (preempted)
            if draw_w > 50:
                base_lbl = _STATE_LABELS.get(seg.state, '')
                if base_lbl:
                    if draw_w > 80:
                        if seg.state == STATE_RUNNING:
                            func_name = self._get_running_func(tid, seg.start_ts, end_ts)
                            display_lbl = f'{base_lbl} ({func_name})' if func_name else base_lbl
                        else:
                            reason = _CAUSE_SHORT.get(seg.cause, '')
                            display_lbl = f'{base_lbl} ({reason})' if reason else base_lbl
                    else:
                        display_lbl = base_lbl
                    p.setFont(lbl_font)
                    p.setPen(QColor('#16181d'))   # high-contrast dark text
                    p.drawText(
                        QRect(draw_x, lane_top, draw_w, LANE_H),
                        Qt.AlignCenter | Qt.TextSingleLine,
                        display_lbl,
                    )


# ── Thread-picker control bar ─────────────────────────────────────────────────

class _ThreadPickerBar(QWidget):
    """
    A compact row of 10 QComboBoxes, one per lane slot.

    The label 'Thread States:' matches the section header convention used
    across CPU Cores, CPU Load, and CPU Freq sections.
    """

    def __init__(self, vm: ThreadStateViewModel, parent=None):
        super().__init__(parent)
        self._vm     = vm
        self._combos: List[QComboBox] = []
        self.setStyleSheet(f'background: {BG_PANEL};')

        hl = QHBoxLayout(self)
        hl.setContentsMargins(2, 2, 2, 2)
        hl.setSpacing(4)

        # Label styled with GOLD to match section header conventions
        lbl = QLabel('Thread States:')
        lbl.setStyleSheet(
            f'color: {GOLD}; font-size: 8pt; font-weight: bold; border: none;')
        hl.addWidget(lbl)

        for slot_idx in range(MAX_SLOTS):
            combo = QComboBox()
            combo.setFixedWidth(100)
            combo.setStyleSheet(
                f'QComboBox {{ background: {BG_DARK}; color: {TEXT_COLOR}; '
                f'font-size: 7pt; border: 1px solid {SEP_COLOR}; padding: 1px; }}'
                f'QComboBox QAbstractItemView {{ background: {BG_DARK}; '
                f'color: {TEXT_COLOR}; font-size: 7pt; }}'
            )
            combo.currentIndexChanged.connect(
                lambda idx, s=slot_idx, c=combo: self._on_combo_changed(s, c)
            )
            self._combos.append(combo)
            hl.addWidget(combo)

        hl.addStretch()

    def populate(self) -> None:
        """Rebuild all combo boxes from vm.all_thread_names()."""
        all_threads = self._vm.all_thread_names()

        for slot_idx, combo in enumerate(self._combos):
            combo.blockSignals(True)
            combo.clear()
            active_tid = (
                self._vm.active_slots[slot_idx]
                if slot_idx < len(self._vm.active_slots) else None
            )
            current_row = 0
            for row_idx, (tid, name, ready_time) in enumerate(all_threads):
                label = f'{name}  ({ready_time * 1000:.1f}ms)'
                combo.addItem(label, userData=tid)
                if tid == active_tid:
                    current_row = row_idx
            combo.setCurrentIndex(current_row)
            combo.blockSignals(False)

    def _on_combo_changed(self, slot_idx: int, combo: QComboBox) -> None:
        new_tid = combo.currentData()
        if new_tid is not None:
            self._vm.swap_lane(slot_idx, int(new_tid))


# ── Public composite widget ───────────────────────────────────────────────────

class ThreadStateCanvas(QWidget):
    """
    Composite widget: thread-picker bar + frozen sidebar + OpenGL lane canvas.

    Layout:
        ┌──────────────────────────────────────────────────────────────────┐
        │  Thread States: [combo0] [combo1] … [combo9]  ← _ThreadPickerBar│
        ├──────────────────────────────────────────────────────────────────┤
        │  _ThreadStatesYAxis  │  _LaneCanvas                              │
        │  > Thread States     │  ══ RUNNING ══│═ BLOCKED ═│═ READY ═      │
        │  thread_name         │  ═ BLOCKED ═ │══ RUNNING ══│              │
        │  …                   │  …                                        │
        └──────────────────────────────────────────────────────────────────┘

    Usage:
        canvas = ThreadStateCanvas(vm, sm)
        canvas.load_complete()              # after worker finishes
        canvas.set_viewport(t_start, t_end) # from main timeline zoom/pan
    """

    def __init__(self, vm: ThreadStateViewModel, sm, parent=None):
        super().__init__(parent)
        self._vm = vm
        self._sm = sm
        self.setStyleSheet(f'background: {BG_DARK};')

        vbox = QVBoxLayout(self)
        vbox.setContentsMargins(0, 0, 0, 0)
        vbox.setSpacing(0)

        # ── Thread-picker control bar ─────────────────────────────────────────
        self._picker = _ThreadPickerBar(vm, self)
        vbox.addWidget(self._picker)

        # ── Thin separator between picker and lanes ───────────────────────────
        sep = QFrame()
        sep.setFrameShape(QFrame.HLine)
        sep.setStyleSheet(f'color: {SEP_COLOR};')
        sep.setFixedHeight(1)
        vbox.addWidget(sep)

        # ── Lanes row: frozen sidebar + OpenGL canvas ─────────────────────────
        lanes_row = QWidget(self)
        lanes_row.setStyleSheet(f'background: {BG_DARK};')
        hl = QHBoxLayout(lanes_row)
        hl.setContentsMargins(0, 0, 0, 0)
        hl.setSpacing(0)

        self._yaxis  = _ThreadStatesYAxis(vm, lanes_row)
        self._canvas = _LaneCanvas(vm, sm, lanes_row)

        hl.addWidget(self._yaxis)
        hl.addWidget(self._canvas)

        vbox.addWidget(lanes_row, stretch=1)

        # Connect ViewModel state changes to canvas and sidebar repaints
        vm.state_changed.connect(self._canvas.update)
        vm.state_changed.connect(self._yaxis.update)

    # ── Public API ─────────────────────────────────────────────────────────────

    def set_trace_data(self, trace_data) -> None:
        """Pass TraceData to the lane canvas for RUNNING function attribution."""
        self._canvas.set_trace_data(trace_data)

    def set_resolver(self, resolver) -> None:
        """Pass an ELF symbol resolver to the lane canvas for PC resolution."""
        self._canvas.set_resolver(resolver)

    def load_complete(self) -> None:
        """
        Call after ThreadStateWorker emits finished() and
        vm.initialize_slots() has been called.

        Rebuilds the thread-picker combos and triggers an initial repaint.
        """
        self._picker.populate()
        self._canvas.update()
        self._yaxis.update()

    def set_viewport(self, t_start: float, t_end: float) -> None:
        """
        Synchronize the visible time bounds from the main CPU Timeline Canvas.

        The canvas computes scale_x and offset_x dynamically on every
        paintGL() call using its actual current widget width.

        Args:
            t_start: Left edge of the visible window (relative seconds).
            t_end:   Right edge of the visible window (relative seconds).
        """
        self._vm.set_viewport(t_start, t_end)