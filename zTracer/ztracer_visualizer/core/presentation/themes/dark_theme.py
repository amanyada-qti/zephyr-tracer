# SPDX-License-Identifier: Apache-2.0

"""
@file dark_theme.py
@brief Global design system — centralized color palette, dimensions, and formatters.

All UI components consume layout dimensions and colors exclusively from this
module.  No hard-coded pixel values or color strings exist anywhere else in
the presentation layer.

Design system: Monokai-Eclipse Dark Theme
  - Optimized for long diagnostic sessions under low-light conditions.
  - High-contrast thread colors for dense CPU timeline lanes.
  - Monospaced typography for all data tables and symbol viewers.
"""

from __future__ import annotations

from typing import Optional

# ── Background palette ────────────────────────────────────────────────────────
BG_DARK   = '#1e222b'   # Main canvas background
BG_PANEL  = '#16181d'   # Side docks, panels, and tab bars
BG_ROW_A  = '#1e222b'   # Alternating table row A
BG_ROW_B  = '#1a1e26'   # Alternating table row B
BG_HEADER = '#12141a'   # Table / dock title headers

# ── Foreground palette ────────────────────────────────────────────────────────
TEXT_COLOR = '#e6edf3'   # Primary text
DIM_COLOR  = '#8b949e'   # Secondary / metadata text
GOLD       = '#e3b341'   # Accent / highlight / selected
GREEN_OK   = '#3fb950'   # Success / loaded state
RED_ERR    = '#f85149'   # Error / migration / flag markers
ORANGE     = '#f0883e'   # Warning / ROM usage

# ── Structural colors ─────────────────────────────────────────────────────────
SEP_COLOR  = '#2d3139'   # Splitter handles, borders, separators
GRID_COLOR = '#252930'   # Timeline grid lines

# ── CPU lane colors ───────────────────────────────────────────────────────────
CPU_COLORS = ['#58a6ff', '#3fb950', '#e3b341', '#f85149']

# ── Thread color — canonical implementation lives in domain.models.trace ─────
# Imported here so all presentation widgets resolve thread colors through the
# same golden-angle HSL generator used by the parser (strategies.py).
# This guarantees that CPU lane blocks and thread legend swatches always
# display the exact same color for any given thread index.
from core.domain.models.trace import thread_color  # noqa: E402

# Pre-computed palette for the first 50 thread indices
THREAD_COLORS = [thread_color(i) for i in range(50)]


# ── Global dimension constants ────────────────────────────────────────────────
# All values are in logical pixels (device-independent).
# The Qt layout engine scales these for high-DPI displays automatically.

GLOBAL_DIMENSIONS = {
    # Static chrome
    'menu_bar_height':        25,
    'toolbar_height':         38,
    'status_strip_height':    22,
    # Timeline
    'timeline_lane_height':   52,
    'timeline_load_height':   80,
    'timeline_ruler_height':  44,
    # Splitters
    'splitter_handle_width':   4,
    # Dock titles
    'dock_title_padding':      6,
    # Typography
    'font_size_monospace':     9,
    'font_size_sans':         10,
    'font_size_header':       10,
    # Zoom
    'zoom_in_factor':          2.0,
    'zoom_out_factor':         0.5,
    'pan_fraction':            0.20,
    'min_range_s':             1e-4,
}

# ── Zoom / navigation constants ───────────────────────────────────────────────
ZOOM_IN_FACTOR  = GLOBAL_DIMENSIONS['zoom_in_factor']
ZOOM_OUT_FACTOR = GLOBAL_DIMENSIONS['zoom_out_factor']
PAN_FRACTION    = GLOBAL_DIMENSIONS['pan_fraction']
MIN_RANGE_S     = GLOBAL_DIMENSIONS['min_range_s']

# ── SMP configuration ─────────────────────────────────────────────────────────
NUM_CPUS    = 2
NUM_WORKERS = 0

# ── Memory chart colors ───────────────────────────────────────────────────────
HEAP_ALLOC_COLOR  = '#58a6ff'
HEAP_FREE_COLOR   = '#3fb950'
HEAP_HWM_COLOR    = '#f85149'
SLAB_USED_COLOR   = '#bc8cff'
SLAB_FREE_COLOR   = '#3fb950'
STACK_TOTAL_COLOR = '#e3b341'
PHYS_USED_COLOR   = '#58a6ff'
PHYS_FREE_COLOR   = '#3fb950'
ROM_USED_COLOR    = '#f0883e'
DYN_USED_COLOR    = '#58a6ff'
DYN_AVAIL_COLOR   = '#3fb950'

# ── QSS stylesheet fragments ──────────────────────────────────────────────────

MAIN_WINDOW_QSS = f"""
QMainWindow {{
    background: {BG_DARK};
}}
QDockWidget {{
    background: {BG_PANEL};
    color: {TEXT_COLOR};
}}
QDockWidget::title {{
    background: {BG_PANEL};
    color: {GOLD};
    font-weight: bold;
    padding: 4px;
    border-bottom: 1px solid {SEP_COLOR};
}}
QSplitter::handle {{
    background: {SEP_COLOR};
}}
QScrollBar:vertical {{
    background: {BG_PANEL};
    width: 10px;
}}
QScrollBar::handle:vertical {{
    background: {SEP_COLOR};
    border-radius: 4px;
    min-height: 20px;
}}
QScrollBar:horizontal {{
    background: {BG_PANEL};
    height: 10px;
}}
QScrollBar::handle:horizontal {{
    background: {SEP_COLOR};
    border-radius: 4px;
    min-width: 20px;
}}
QTabWidget::pane {{
    border: 1px solid {SEP_COLOR};
    background: {BG_PANEL};
}}
QTabBar::tab {{
    background: {BG_DARK};
    color: {DIM_COLOR};
    padding: 4px 12px;
    border: 1px solid {SEP_COLOR};
    border-bottom: none;
}}
QTabBar::tab:selected {{
    background: {BG_PANEL};
    color: {GOLD};
    border-bottom: 2px solid {GOLD};
}}
QTabBar::tab:hover {{
    color: {TEXT_COLOR};
}}
"""

MENU_BAR_QSS = f"""
QMenuBar {{
    background: {BG_PANEL};
    color: {TEXT_COLOR};
}}
QMenuBar::item:selected {{
    background: {SEP_COLOR};
}}
QMenu {{
    background: {BG_PANEL};
    color: {TEXT_COLOR};
    border: 1px solid {SEP_COLOR};
}}
QMenu::item:selected {{
    background: {SEP_COLOR};
}}
"""

TOOLBAR_QSS = f"""
QToolBar {{
    background: {BG_PANEL};
    border-bottom: 1px solid {SEP_COLOR};
    spacing: 4px;
    padding: 2px;
}}
QToolButton {{
    color: {TEXT_COLOR};
    background: transparent;
    border: none;
    padding: 3px 8px;
    font-size: 9pt;
}}
QToolButton:hover {{
    background: {SEP_COLOR};
    border-radius: 3px;
}}
QToolButton:pressed {{
    background: {BG_DARK};
}}
"""

STATUS_BAR_QSS = f"""
QStatusBar {{
    background: {BG_PANEL};
    color: {DIM_COLOR};
    font-size: 8pt;
    font-family: monospace;
}}
"""

TABLE_QSS = f"""
QTableView {{
    background: {BG_DARK};
    color: {TEXT_COLOR};
    gridline-color: {SEP_COLOR};
    font-family: monospace;
    font-size: 8pt;
    selection-background-color: {SEP_COLOR};
    selection-color: {GOLD};
    border: none;
}}
QHeaderView::section {{
    background: {BG_HEADER};
    color: {DIM_COLOR};
    padding: 4px;
    border: none;
    border-right: 1px solid {SEP_COLOR};
    border-bottom: 1px solid {SEP_COLOR};
    font-size: 8pt;
}}
"""

# ── Utility formatters ────────────────────────────────────────────────────────

def fmt_time(t: float) -> str:
    """Format a time value in seconds to a human-readable string."""
    if t >= 1.0:
        return f'{t:.3f}s'
    if t >= 1e-3:
        return f'{t * 1e3:.2f}ms'
    if t >= 1e-6:
        return f'{t * 1e6:.1f}µs'
    return f'{t * 1e9:.0f}ns'


def fmt_bytes(b: Optional[int]) -> str:
    """Format a byte count to a human-readable string."""
    if b is None:
        return 'N/A'
    if b >= 1_048_576:
        return f'{b / 1_048_576:.1f} MB'
    if b >= 1_024:
        return f'{b / 1_024:.1f} KB'
    return f'{b} B'