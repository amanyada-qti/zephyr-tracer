# SPDX-License-Identifier: Apache-2.0

"""
@file analyzer_provider.py
@brief Offline (post-process) TraceProvider implementation.

Loads a static babeltrace2-decoded trace file once, builds TraceData and
StateSegment timelines on background QThreads, then emits the provider
signals so the shared presentation layer can render the data.

Usage (from post_process/main.py):
    provider = AnalyzerProvider(trace_path, elf_path, parent=window)
    provider.trace_initialized.connect(window.on_trace_ready)
    provider.ranked_threads_updated.connect(window.on_threads_ranked)
    provider.start()
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Optional

from PySide6.QtCore import QObject

from core.application.providers.base_provider import TraceProvider
from core.application.use_cases.load_trace import LoadTraceUseCase
from core.domain.models.trace import TraceData
from core.domain.parsers.thread_state_machine import ThreadStateMachine
from core.infrastructure.workers.load_worker import TraceLoadThread
from core.infrastructure.workers.symbol_resolver_worker import SymbolResolverWorker
from core.infrastructure.workers.thread_state_worker import ThreadStateWorker

_log = logging.getLogger(__name__)


class AnalyzerProvider(TraceProvider):
    """
    Offline trace provider.

    Lifecycle:
      1. :meth:`start` → spawns :class:`TraceLoadThread`.
      2. ``TraceLoadThread.finished`` → emits :attr:`trace_initialized`.
      3. Spawns :class:`ThreadStateWorker` on the same trace file.
      4. ``ThreadStateWorker.finished`` → emits :attr:`ranked_threads_updated`.
      5. Optionally: :meth:`request_symbol_resolution` → spawns
         :class:`SymbolResolverWorker` → emits :attr:`symbols_resolved`.
    """

    def __init__(
        self,
        trace_path: str,
        elf_path: Optional[str] = None,
        parent: Optional[QObject] = None,
    ) -> None:
        super().__init__(parent)
        self._trace_path = trace_path
        self._elf_path   = elf_path

        self._load_thread:   Optional[TraceLoadThread]      = None
        self._ts_worker:     Optional[ThreadStateWorker]    = None
        self._sym_worker:    Optional[SymbolResolverWorker] = None
        self._thread_state_sm: Optional[ThreadStateMachine] = None

    # ── TraceProvider interface ───────────────────────────────────────────────

    def start(self) -> None:
        """Start async trace loading."""
        _log.debug('AnalyzerProvider.start: %s', self._trace_path)
        self._load_thread = TraceLoadThread(self._trace_path, parent=self)
        self._load_thread.finished.connect(self._on_load_finished)
        self._load_thread.error.connect(self._on_load_error)
        self._load_thread.start()

    def stop(self) -> None:
        """Interrupt any running background workers."""
        for worker in (self._load_thread, self._ts_worker, self._sym_worker):
            if worker is not None and worker.isRunning():
                worker.quit()
                worker.wait(2000)

    def request_symbol_resolution(self, elf_path: str, pcs: list) -> None:
        """Resolve PC addresses to symbol names via addr2line."""
        if not pcs:
            return
        self._sym_worker = SymbolResolverWorker(elf_path, pcs, parent=self)
        self._sym_worker.finished.connect(self.symbols_resolved.emit)
        self._sym_worker.start()

    # ── Private slots ─────────────────────────────────────────────────────────

    def _on_load_finished(self, trace_data: TraceData) -> None:
        self._trace_data = trace_data
        _log.debug(
            'AnalyzerProvider: trace loaded — %d events, %.2fs',
            trace_data.total_parsed_events(),
            trace_data.total_duration,
        )
        self.trace_initialized.emit(trace_data)
        self._start_thread_state_worker(trace_data)

    def _on_load_error(self, msg: str) -> None:
        _log.error('AnalyzerProvider load error: %s', msg)
        self.error.emit(msg)

    def _start_thread_state_worker(self, trace_data: TraceData) -> None:
        self._thread_state_sm = ThreadStateMachine()
        self._ts_worker = ThreadStateWorker(
            trace_data.path, self._thread_state_sm, parent=self)
        self._ts_worker.finished.connect(self.ranked_threads_updated.emit)
        self._ts_worker.error.connect(
            lambda msg: _log.warning('ThreadStateWorker error: %s', msg))
        self._ts_worker.start()