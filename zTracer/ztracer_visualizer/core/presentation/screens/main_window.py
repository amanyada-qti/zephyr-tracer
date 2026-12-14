# SPDX-License-Identifier: Apache-2.0

"""
@file main_window.py
@brief Unified Single-Page Dockable Interface (SPDI) main application window.

Layout:
  - CPU Timeline (central widget, with frozen YAxisWidget sidebar)
  - Thread Representation + Selection Details (right dock, tabbed)
  - Events Grid (bottom dock)
  - Memory Dashboard  → independent modeless window (View → Memory Utilization)
  - Heap Profiler     → independent modeless window (View → Heap Profiler)

Trace loading runs in a background QThread via TraceLoadThread.
Layout state is managed by LayoutViewModel (SSoT).
"""

from __future__ import annotations

from pathlib import Path
from typing import Optional

from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QAction, QColor, QKeySequence, QPalette
from PySide6.QtWidgets import (
    QApplication, QDockWidget, QFileDialog, QLabel,
    QMainWindow, QMessageBox, QProgressDialog, QScrollArea,
    QTabWidget, QVBoxLayout, QWidget,
)

from core.application.services.layout_manager import LayoutManager
from core.domain.models.trace import TraceData
from core.infrastructure.storage.layout_store_adapter import LayoutStoreAdapter
from core.infrastructure.workers.load_worker import TraceLoadThread
from core.presentation.screens.components.details_panel import DetailsPanel
from core.presentation.screens.components.events_grid import EventsGrid
from core.presentation.screens.components.heap_profiler import HeapProfilerPanel
from core.presentation.screens.components.memory_dashboard import MemoryDashboard
from core.presentation.screens.components.thread_legend import ThreadLegendPanel
from core.presentation.screens.components.timeline_canvas import TimelineCanvas

# Thread State subsystem
from core.domain.parsers.thread_state_machine import ThreadStateMachine
from core.infrastructure.workers.thread_state_worker import ThreadStateWorker
from core.infrastructure.symbol_resolver.pyelf_adapter import ElfSymbolResolver
from core.presentation.viewmodels.thread_state_viewmodel import ThreadStateViewModel
from core.presentation.themes.dark_theme import (
    BG_DARK, BG_PANEL, DIM_COLOR, GOLD, GREEN_OK, MAIN_WINDOW_QSS,
    MENU_BAR_QSS, RED_ERR, SEP_COLOR, STATUS_BAR_QSS, TEXT_COLOR,
    TOOLBAR_QSS, fmt_time,
)
from core.presentation.viewmodels.layout_viewmodel import LayoutViewModel
from core.presentation.viewmodels.timeline_viewmodel import TimelineViewModel

# Provider interface (optional — only used in live mode)
try:
    from core.application.providers.base_provider import TraceProvider as _TraceProvider
except ImportError:
    _TraceProvider = None  # type: ignore[assignment,misc]


class MainWindow(QMainWindow):
    """
    Unified SPDI main application window.

    Memory Dashboard and Heap Profiler are independent modeless windows
    accessible via the View menu, matching the legacy visualizer design.

    Parameters
    ----------
    mode : str
        'post_process' (default) — offline trace analysis.
        'live'                   — real-time streaming dashboard.
        In live mode:
          - EventsGrid is omitted (no per-event table overhead on every tick).
          - RangeSelectionSection is omitted from TimelineCanvas.
          - HeapProfiler shows only Tab 1 (Allocations); Tabs 2 & 3 are omitted.
          - Follow-Live and Pause/Inspect toolbar buttons are added.
    """

    def __init__(self, mode: str = 'post_process',
                 parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self._mode = mode

        # ── Services ──────────────────────────────────────────────────────────
        self._layout_manager = LayoutManager()
        self._layout_store   = LayoutStoreAdapter()
        self._layout_vm      = LayoutViewModel(self._layout_manager, self._layout_store, self)
        self._timeline_vm    = TimelineViewModel(self)

        # Thread State ViewModels — post-process mode only.  The Thread State
        # Timeline (per-thread RUNNING/READY/BLOCKED lanes) is a post-process
        # exclusive feature (see docs/02-system-architecture.md §2.7.3); in
        # live mode TimelineCanvas is built without a Thread State section at
        # all (ts_vm=None, ts_sm=None below), so no SM/VM is needed.
        self._thread_state_sm: Optional[ThreadStateMachine]   = None
        self._thread_state_vm: Optional[ThreadStateViewModel] = None
        if self._mode == 'post_process':
            self._thread_state_sm = ThreadStateMachine()
            self._thread_state_vm = ThreadStateViewModel(self._thread_state_sm, self)
        self._thread_state_worker: Optional[ThreadStateWorker] = None

        self._trace_data:    Optional[TraceData]      = None
        self._load_thread:   Optional[TraceLoadThread] = None

        # Shared ELF symbol resolver — used by both the Heap Profiler and the
        # Thread State Canvas for PC-to-function-name resolution.
        self._resolver = ElfSymbolResolver()

        # ── Window setup ──────────────────────────────────────────────────────
        self.setWindowTitle('zTracer')
        self.resize(1600, 900)
        self._apply_dark_palette()
        self.setStyleSheet(MAIN_WINDOW_QSS)

        # ── Build panels ──────────────────────────────────────────────────────
        # Thread State Timeline nested section is omitted entirely in live
        # mode by passing ts_vm=None, ts_sm=None (TimelineCanvas handles this).
        self._timeline  = TimelineCanvas(
            self._timeline_vm, self._thread_state_vm, self._thread_state_sm,
            mode=self._mode, parent=self)
        self._legend    = ThreadLegendPanel(self._timeline_vm, self)
        self._details   = DetailsPanel(self._timeline_vm, self)

        # EventsGrid: omitted in live mode to eliminate per-tick table overhead
        self._events: Optional[EventsGrid] = None
        if self._mode == 'post_process':
            self._events = EventsGrid(self)

        # Memory Dashboard and Heap Profiler are independent modeless windows
        self._memory    = MemoryDashboard()
        self._memory.setWindowTitle('Memory Dashboard')
        self._memory.resize(1200, 700)

        # Heap Profiler — post-process only.  It depends on call-stack and
        # per-thread heap-peak data that the live CtfStreamListener does not
        # (and cannot incrementally) reconstruct, so the whole window is
        # omitted in live mode (see docs/02-system-architecture.md §2.7.3).
        self._heap: Optional[HeapProfilerPanel] = None
        if self._mode == 'post_process':
            self._heap = HeapProfilerPanel(mode=self._mode)
            self._heap.setWindowTitle('Heap Profiler')
            self._heap.resize(1200, 700)
            # Sync ELF path from Heap Profiler to CPU Dashboard resolver.
            # When the user loads an ELF in the Heap Profiler and clicks
            # "Resolve Symbols", the elf_resolved signal fires and we update
            # self._resolver so the Thread State Canvas call timeline tooltip
            # can resolve function names without requiring a separate
            # File → Set ELF path… step in the main window.
            self._heap.elf_resolved.connect(self._on_heap_elf_resolved)

        # ── Global dashboard scroll container ─────────────────────────────────
        # Wraps TimelineCanvas + EventsGrid in one vertically scrollable area
        # so all sections (including the event table) are reachable on small
        # displays without independent per-section vertical scrollbars.
        dashboard_content = QWidget()
        dashboard_content.setStyleSheet(f'background: {BG_DARK};')
        dashboard_vbox = QVBoxLayout(dashboard_content)
        dashboard_vbox.setContentsMargins(0, 0, 0, 0)
        dashboard_vbox.setSpacing(0)
        dashboard_vbox.addWidget(self._timeline)
        if self._events is not None:
            dashboard_vbox.addWidget(self._events)

        self._dashboard_scroll = QScrollArea()
        self._dashboard_scroll.setWidget(dashboard_content)
        self._dashboard_scroll.setWidgetResizable(True)
        self._dashboard_scroll.setVerticalScrollBarPolicy(Qt.ScrollBarAsNeeded)
        self._dashboard_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAsNeeded)
        self._dashboard_scroll.setStyleSheet(
            f'QScrollArea {{ border: none; background: {BG_DARK}; }}'
        )

        # ── Central widget ────────────────────────────────────────────────────
        self.setCentralWidget(self._dashboard_scroll)

        # ── Right dock: Thread Legend + Selection Details (tabbed) ────────────
        right_tabs = QTabWidget()
        right_tabs.setStyleSheet(f'background: {BG_PANEL};')
        right_tabs.addTab(self._legend,  'Threads')
        right_tabs.addTab(self._details, 'Details')

        right_dock = QDockWidget('Panels', self)
        right_dock.setObjectName('right_dock')
        right_dock.setWidget(right_tabs)
        right_dock.setFeatures(
            QDockWidget.DockWidgetMovable |
            QDockWidget.DockWidgetFloatable |
            QDockWidget.DockWidgetClosable,
        )
        right_dock.setMinimumWidth(220)
        self.addDockWidget(Qt.RightDockWidgetArea, right_dock)

        # ── Status bar ────────────────────────────────────────────────────────
        self._status_file = QLabel(
            'Open a ztrace/ folder or decoded trace file  (File → Open  or  Ctrl+O)')
        self._status_info = QLabel('')
        self._status_zoom = QLabel('')
        sb = self.statusBar()
        sb.setStyleSheet(STATUS_BAR_QSS)
        sb.addWidget(self._status_file)
        sb.addPermanentWidget(self._status_info)
        sb.addPermanentWidget(self._status_zoom)

        # ── Menu & toolbar ────────────────────────────────────────────────────
        self._build_menu()
        self._build_toolbar()

        # ── Signal connections ────────────────────────────────────────────────
        self._timeline.x_range_changed.connect(self._on_viewport_changed)

        # ── Restore layout ────────────────────────────────────────────────────
        self._layout_vm.restore_on_startup()

    # ── Menu ──────────────────────────────────────────────────────────────────

    def _build_menu(self) -> None:
        mb = self.menuBar()
        mb.setStyleSheet(MENU_BAR_QSS)

        # File
        file_menu = mb.addMenu('&File')
        act_open = QAction('&Open trace…', self)
        act_open.setShortcut(QKeySequence.Open)
        act_open.triggered.connect(self.open_file_dialog)
        file_menu.addAction(act_open)

        act_elf = QAction('Set &ELF path…', self)
        act_elf.triggered.connect(self._set_elf_dialog)
        file_menu.addAction(act_elf)

        file_menu.addSeparator()
        act_quit = QAction('&Quit', self)
        act_quit.setShortcut(QKeySequence.Quit)
        act_quit.triggered.connect(self.close)
        file_menu.addAction(act_quit)

        # View
        view_menu = mb.addMenu('&View')
        act_fit = QAction('&Fit to window  (F)', self)
        act_fit.triggered.connect(self._timeline.fit)
        view_menu.addAction(act_fit)
        act_zi = QAction('Zoom &In  (W)', self)
        act_zi.triggered.connect(self._timeline.zoom_in)
        view_menu.addAction(act_zi)
        act_zo = QAction('Zoom &Out  (S)', self)
        act_zo.triggered.connect(self._timeline.zoom_out)
        view_menu.addAction(act_zo)
        view_menu.addSeparator()

        act_mig = QAction('Show &Migration Markers', self)
        act_mig.setCheckable(True)
        act_mig.setChecked(False)
        act_mig.toggled.connect(self._timeline.set_show_migrations)
        view_menu.addAction(act_mig)
        view_menu.addSeparator()

        act_flags = QAction('🚩 Clear All &Flags', self)
        act_flags.setShortcut('Ctrl+Shift+C')
        act_flags.triggered.connect(self._timeline.clear_flags)
        view_menu.addAction(act_flags)
        view_menu.addSeparator()

        # Memory Dashboard and Heap Profiler as independent modeless windows
        act_mem = QAction('&Memory Dashboard', self)
        act_mem.setShortcut('Ctrl+M')
        act_mem.setToolTip(
            'Open Memory Dashboard window — stack, heap, slab, and RAM charts.')
        act_mem.triggered.connect(self._show_memory)
        view_menu.addAction(act_mem)

        # Heap Profiler menu action — post-process only (see docs §2.7.3)
        if self._mode == 'post_process':
            act_heap = QAction('&Heap Profiler', self)
            act_heap.setShortcut('Ctrl+H')
            act_heap.setToolTip(
                'Open Heap Profiler window — allocation-site call stack analysis.\n'
                'Requires CONFIG_FRAME_POINTER=y in build.')
            act_heap.triggered.connect(self._show_heap_profiler)
            view_menu.addAction(act_heap)
        view_menu.addSeparator()

        act_reset = QAction('&Reset Layout', self)
        act_reset.triggered.connect(self._reset_layout)
        view_menu.addAction(act_reset)

        # Navigate
        nav_menu = mb.addMenu('&Navigate')
        for label, slot in [
            ('Pan &Left  (A)',    self._timeline.pan_left),
            ('Pan &Right  (D)',   self._timeline.pan_right),
            ('Jump to &Start',    self._timeline.jump_to_start),
            ('Jump to &End',      self._timeline.jump_to_end),
        ]:
            act = QAction(label, self)
            act.triggered.connect(slot)
            nav_menu.addAction(act)

        # Help
        help_menu = mb.addMenu('&Help')
        act_about = QAction('&About', self)
        act_about.triggered.connect(self._show_about)
        help_menu.addAction(act_about)
        act_keys = QAction('&Keyboard Shortcuts', self)
        act_keys.triggered.connect(self._show_shortcuts)
        help_menu.addAction(act_keys)

    # ── Toolbar ───────────────────────────────────────────────────────────────

    def _build_toolbar(self) -> None:
        tb = self.addToolBar('Main')
        tb.setMovable(False)
        tb.setStyleSheet(TOOLBAR_QSS)

        def _act(label, tip, slot):
            a = QAction(label, self)
            a.setToolTip(tip)
            a.triggered.connect(slot)
            tb.addAction(a)

        _act('📂 Open',  'Open trace file  (Ctrl+O)',  self.open_file_dialog)
        tb.addSeparator()
        _act('🔍+',      'Zoom In  (W)',               self._timeline.zoom_in)
        _act('🔍−',      'Zoom Out  (S)',              self._timeline.zoom_out)
        _act('⊡ Fit',    'Fit to window  (F)',         self._timeline.fit)
        tb.addSeparator()
        _act('◀◀ Start', 'Jump to start  (Home)',      self._timeline.jump_to_start)
        _act('◀ Pan',    'Pan left  (A)',              self._timeline.pan_left)
        _act('Pan ▶',    'Pan right  (D)',             self._timeline.pan_right)
        _act('End ▶▶',   'Jump to end  (End)',         self._timeline.jump_to_end)
        tb.addSeparator()

        # ── Live-mode toolbar buttons ─────────────────────────────────────────
        if self._mode == 'live':
            act_follow = QAction('▶ Follow Live', self)
            act_follow.setToolTip(
                'Follow Live — viewport auto-scrolls to the latest timestamp.\n'
                'Zoom or pan to automatically enter Pause/Inspect mode.')
            act_follow.setCheckable(True)
            act_follow.setChecked(False)
            act_follow.toggled.connect(self._timeline_vm.set_follow_live)
            self._timeline_vm.follow_live_changed.connect(
                lambda active: act_follow.setChecked(active))
            tb.addAction(act_follow)
            self._act_follow_live = act_follow

            act_pause = QAction('⏸ Pause', self)
            act_pause.setToolTip(
                'Pause/Inspect — freeze the viewport while events buffer.\n'
                'Click Follow Live to resume auto-scrolling.')
            act_pause.setCheckable(True)
            act_pause.setChecked(False)
            act_pause.toggled.connect(self._timeline_vm.set_live_paused)
            self._timeline_vm.live_paused_changed.connect(
                lambda paused: act_pause.setChecked(paused))
            tb.addAction(act_pause)
            self._act_live_pause = act_pause
            tb.addSeparator()

        # Flag-mode toggle — checkable, wires to the interaction gate
        act_flag_mode = QAction('🚩 Flag Mode', self)
        act_flag_mode.setToolTip(
            'Toggle Flag Mode  (Ctrl+Shift+F)\n'
            'ON : click timeline to place/remove flags and set range selection.\n'
            'OFF: flag and range interactions are completely disabled.')
        act_flag_mode.setCheckable(True)
        act_flag_mode.setChecked(False)
        act_flag_mode.setShortcut('Ctrl+Shift+F')
        act_flag_mode.toggled.connect(self._timeline_vm.set_flag_mode_active)
        # Update toolbar button appearance when mode changes
        self._timeline_vm.flag_mode_changed.connect(
            lambda active: act_flag_mode.setText(
                '🚩 Flag Mode ●' if active else '🚩 Flag Mode'))
        tb.addAction(act_flag_mode)
        self._act_flag_mode = act_flag_mode

    # ── File loading ──────────────────────────────────────────────────────────

    def open_file_dialog(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self, 'Open decoded trace file',
            str(Path.cwd()), 'Text files (*.txt);;All files (*.*)')
        if path:
            self.load_file(path)

    def load_file(self, path: str) -> None:
        self._status_file.setText(f'Loading: {Path(path).name}…')
        self._status_file.setStyleSheet(f'color: {GOLD};')

        self._progress = QProgressDialog(
            f'Parsing {Path(path).name}…', None, 0, 0, self)
        self._progress.setWindowTitle('Loading trace')
        self._progress.setWindowModality(Qt.WindowModal)
        self._progress.setMinimumDuration(300)
        self._progress.show()

        self._load_thread = TraceLoadThread(path)
        self._load_thread.finished.connect(self._on_load_finished)
        self._load_thread.error.connect(self._on_load_error)
        self._load_thread.start()

    def _on_load_finished(self, trace_data: TraceData) -> None:
        self._progress.close()
        self._trace_data = trace_data

        # Distribute to all panels
        self._timeline_vm.load_trace(trace_data)
        self._timeline.load_trace(trace_data)
        self._legend.load_trace(trace_data)
        self._details.load_trace(trace_data)
        if self._events is not None:
            self._events.load_trace(trace_data)

        # Modeless windows receive trace reference (lazy-loaded on show)
        self._memory.load_trace(trace_data)
        if self._heap is not None:
            self._heap.load_trace(trace_data)

        # ── Launch asynchronous Thread-State Worker (post-process only) ───────
        # Parses thread_sched_ready / thread_switched_in / thread_switched_out
        # on a dedicated QThread so the main Qt event loop is never blocked.
        # The worker pre-computes the Top-10 ranking before emitting finished().
        if self._thread_state_vm is not None:
            self._thread_state_sm = ThreadStateMachine()   # fresh SM for this trace
            self._thread_state_vm._sm = self._thread_state_sm  # rebind VM to new SM
            self._thread_state_worker = ThreadStateWorker(
                trace_data.path, self._thread_state_sm, self)

            def _on_ts_finished(ranked_threads: list) -> None:
                self._thread_state_vm.initialize_slots(ranked_threads)
                self._timeline.load_thread_state_complete()

            self._thread_state_worker.finished.connect(_on_ts_finished)
            self._thread_state_worker.start()

        # Pass TraceData to the thread state canvas so it can build the
        # per-thread callstack sample index for RUNNING function attribution.
        if (self._timeline._thread_state_section is not None):
            self._timeline._thread_state_section.set_trace_data(trace_data)
            # Also pass the current resolver (may already have an ELF path)
            self._timeline._thread_state_section.set_resolver(self._resolver)

        name  = Path(trace_data.path).name
        n_ev  = trace_data.total_parsed_events()
        n_mig = len(trace_data.migration_events)
        dur   = fmt_time(trace_data.total_duration)

        self._status_file.setText(f'  {name}')
        self._status_file.setStyleSheet(f'color: {GREEN_OK};')
        self._status_info.setText(
            f'Events: {n_ev:,}  |  Migrations: {n_mig}  |  Duration: {dur}  |  ')
        self._status_info.setStyleSheet(f'color: {DIM_COLOR};')
        self.setWindowTitle('zTracer Post Process: CPU dashboard')

    def _on_load_error(self, msg: str) -> None:
        if hasattr(self, '_progress') and self._progress is not None:
            self._progress.close()
        self._status_file.setText('Error loading file')
        self._status_file.setStyleSheet(f'color: {RED_ERR};')
        QMessageBox.critical(self, 'Load Error', msg)

    # ── Provider-based loading (live mode) ────────────────────────────────────

    def connect_provider(self, provider: object) -> None:
        """
        Wire a TraceProvider to this MainWindow.

        Called by live/main.py after creating a LiveProvider.
        The provider drives all data updates; MainWindow only renders.
        """
        provider.trace_initialized.connect(self._on_provider_trace_ready)
        provider.incremental_update.connect(self._on_provider_incremental_update)
        provider.ranked_threads_updated.connect(self._on_provider_threads_ranked)
        provider.error.connect(self._on_load_error)
        self._active_provider = provider

    def _on_provider_trace_ready(self, trace_data: TraceData) -> None:
        """
        Handle the first complete TraceData snapshot from a provider.

        Equivalent to _on_load_finished but without the progress dialog
        and without launching a ThreadStateWorker (the provider owns that).
        """
        self._trace_data = trace_data

        self._timeline_vm.load_trace(trace_data)
        self._timeline.load_trace(trace_data)
        self._legend.load_trace(trace_data)
        self._details.load_trace(trace_data)
        if self._events is not None:
            self._events.load_trace(trace_data)
        self._memory.load_trace(trace_data)
        if self._heap is not None:
            self._heap.load_trace(trace_data)

        # Enable Follow-Live by default when the first batch arrives in live mode
        if self._mode == 'live':
            self._timeline_vm.set_follow_live(True)

        name  = Path(trace_data.path).name if trace_data.path else 'Live Stream'
        n_ev  = trace_data.total_parsed_events()
        n_mig = len(trace_data.migration_events)
        dur   = fmt_time(trace_data.total_duration)

        self._status_file.setText(f'  ● {name}')
        self._status_file.setStyleSheet(f'color: {GREEN_OK};')
        self._status_info.setText(
            f'Events: {n_ev:,}  |  Migrations: {n_mig}  |  Duration: {dur}  |  ')
        self._status_info.setStyleSheet(f'color: {DIM_COLOR};')
        self.setWindowTitle('zTracer Live: CPU dashboard')

    def _on_provider_incremental_update(
        self, trace_data: TraceData, new_events: dict
    ) -> None:
        """
        Handle an incremental TraceData update from a live provider.

        Uses update_live_trace() instead of load_trace() to avoid resetting
        the viewport on every tick.  The viewport is advanced by the ViewModel
        if Follow-Live mode is active.
        """
        self._trace_data = trace_data

        # Update ViewModel without resetting viewport; advances Follow-Live
        self._timeline_vm.update_live_trace(trace_data)
        # Redraw without resetting zoom/scroll; load_trace() would reset it.
        self._timeline.update_live_trace(trace_data)

        # Refresh memory charts with updated time-series data
        self._memory.load_trace(trace_data)

        # Refresh Thread Legend (new threads appended, checkbox state kept)
        # and Selection Details (re-renders the currently-selected segment)
        # on every tick, matching post-process behaviour.
        self._legend.update_live_trace(trace_data)
        self._details.update_live_trace(trace_data)

        # Update event count in status bar
        n_ev  = trace_data.total_parsed_events()
        n_mig = len(trace_data.migration_events)
        dur   = fmt_time(trace_data.total_duration)
        self._status_info.setText(
            f'Events: {n_ev:,}  |  Migrations: {n_mig}  |  Duration: {dur}  |  ')

    def _on_provider_threads_ranked(self, ranked_threads: list) -> None:
        """Handle updated thread rankings from a live provider.

        No-op: the Thread State Timeline is a post-process-only feature
        (see docs/02-system-architecture.md §2.7.3), so _thread_state_vm is
        None in live mode and LiveProvider no longer emits this signal.
        Kept for API compatibility with the TraceProvider interface.
        """
        if self._thread_state_vm is None:
            return
        self._thread_state_vm.initialize_slots(ranked_threads)
        self._timeline.load_thread_state_complete()

    # ── Modeless window management ────────────────────────────────────────────

    def _show_memory(self) -> None:
        self._memory.show()
        self._memory.raise_()
        self._memory.activateWindow()

    def _show_heap_profiler(self) -> None:
        if self._heap is None:
            return
        self._heap.show()
        self._heap.raise_()
        self._heap.activateWindow()

    # ── ELF path ──────────────────────────────────────────────────────────────

    def set_elf_path(self, path: str) -> None:
        if self._heap is not None:
            self._heap.set_elf_path(path)
        # Configure the shared resolver and propagate to the thread state canvas
        self._resolver.set_elf(path)
        if (self._timeline._thread_state_section is not None):
            self._timeline._thread_state_section.set_resolver(self._resolver)

    def _on_heap_elf_resolved(self, elf_path: str) -> None:
        """Sync the ELF path from Heap Profiler to the CPU Dashboard resolver.

        Called when the user loads an ELF in the Heap Profiler window and
        clicks "Resolve Symbols".  Updates self._resolver (ElfSymbolResolver)
        and propagates it to the Thread State Canvas so the call timeline
        tooltip resolves function names without requiring a separate
        File → Set ELF path… step in the main window.

        This is the cross-window sync fix for Issue 4 (function names showing
        as hex addresses in the CPU Dashboard call timeline tooltip).
        """
        if not elf_path:
            return
        self._resolver.set_elf(elf_path)
        if self._timeline._thread_state_section is not None:
            self._timeline._thread_state_section.set_resolver(self._resolver)

    def _set_elf_dialog(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self, 'Select ELF file', '', 'ELF files (*.elf);;All files (*.*)')
        if path:
            self.set_elf_path(path)

    # ── Viewport status ───────────────────────────────────────────────────────

    def _on_viewport_changed(self, t_start: float, t_end: float) -> None:
        if self._trace_data is None:
            return
        t_range    = t_end - t_start
        total      = self._trace_data.total_duration
        zoom_level = total / t_range if t_range > 0 else 1.0
        self._status_zoom.setText(
            f'View: {fmt_time(t_start)} — {fmt_time(t_end)}  '
            f'Range: {fmt_time(t_range)}  '
            f'Zoom: {zoom_level:.1f}×  '
        )
        self._status_zoom.setStyleSheet(f'color: {DIM_COLOR};')

    # ── Layout reset ──────────────────────────────────────────────────────────

    def _reset_layout(self) -> None:
        self._layout_vm.reset_layout()

    # ── Window events ─────────────────────────────────────────────────────────

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._layout_vm.on_window_resized(
            self.width(), self.height(), self.isMaximized())

    def closeEvent(self, event) -> None:
        # Close modeless windows when main window closes
        self._memory.close()
        if self._heap is not None:
            self._heap.close()
        super().closeEvent(event)

    # ── About / shortcuts ─────────────────────────────────────────────────────

    def _show_about(self) -> None:
        QMessageBox.about(
            self, 'About zTracer System Analyzer',
            '<b>zTracer System Analyzer</b><br><br>'
            'Author: Aman Yadav (amanyada) — Qualcomm Inc.<br><br>'
            'An interactive trace viewer for Zephyr RTOS traces<br>'
            'captured via CTF.<br><br>'
            '<b>Input:</b> ztrace/ folder (auto-decoded) or a decoded .txt trace file<br>'
            '<b>Stack:</b> Python + PySide6',
        )

    def _show_shortcuts(self) -> None:
        QMessageBox.information(
            self, 'Keyboard Shortcuts',
            '<b>Timeline Navigation:</b><br>'
            '<table>'
            '<tr><td><b>W / ↑</b></td><td>Zoom in (2×)</td></tr>'
            '<tr><td><b>S / ↓</b></td><td>Zoom out (2×)</td></tr>'
            '<tr><td><b>A / ←</b></td><td>Pan left 20%</td></tr>'
            '<tr><td><b>D / →</b></td><td>Pan right 20%</td></tr>'
            '<tr><td><b>F</b></td><td>Fit to full trace</td></tr>'
            '<tr><td><b>Home</b></td><td>Jump to trace start</td></tr>'
            '<tr><td><b>End</b></td><td>Jump to trace end</td></tr>'
            '<tr><td><b>Scroll ↑</b></td><td>Zoom in (cursor-centred)</td></tr>'
            '<tr><td><b>Scroll ↓</b></td><td>Zoom out (cursor-centred)</td></tr>'
            '</table><br>'
            '<b>Click</b> on a segment to see details.<br>'
            '<b>Ctrl+O</b> to open a trace file.<br>'
            '<b>Ctrl+M</b> to open Memory Dashboard window.<br>'
            '<b>Ctrl+H</b> to open Heap Profiler window.<br><br>'
            '<b>Flag Markers:</b><br>'
            '<table>'
            '<tr><td><b>Shift+Click</b></td>'
            '<td>Place / remove a flag marker</td></tr>'
            '<tr><td><b>Ctrl+Shift+F</b></td>'
            '<td>Toggle Flag Mode (enable/disable flag & range interactions)</td></tr>'
            '<tr><td><b>Ctrl+Shift+C</b></td>'
            '<td>Clear all flag markers</td></tr>'
            '</table>',
        )

    # ── Dark palette ──────────────────────────────────────────────────────────

    def _apply_dark_palette(self) -> None:
        palette = QPalette()
        dark  = QColor(BG_DARK)
        panel = QColor(BG_PANEL)
        text  = QColor(TEXT_COLOR)
        dim   = QColor(DIM_COLOR)
        gold  = QColor(GOLD)
        palette.setColor(QPalette.Window,          dark)
        palette.setColor(QPalette.WindowText,      text)
        palette.setColor(QPalette.Base,            dark)
        palette.setColor(QPalette.AlternateBase,   panel)
        palette.setColor(QPalette.Text,            text)
        palette.setColor(QPalette.Button,          panel)
        palette.setColor(QPalette.ButtonText,      text)
        palette.setColor(QPalette.Highlight,       panel)
        palette.setColor(QPalette.HighlightedText, gold)
        palette.setColor(QPalette.ToolTipBase,     panel)
        palette.setColor(QPalette.ToolTipText,     text)
        palette.setColor(QPalette.PlaceholderText, dim)
        self.setPalette(palette)