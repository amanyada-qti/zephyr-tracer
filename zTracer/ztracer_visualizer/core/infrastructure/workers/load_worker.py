# Copyright (c) 2024 Qualcomm Innovation Center, Inc. All rights reserved.
# SPDX-License-Identifier: BSD-3-Clause-Clear

"""
@file load_worker.py
@brief Background QThread worker for non-blocking trace file loading.

Runs the trace loading use case in a dedicated OS thread, keeping the GUI
thread free for user interaction and rendering throughout the parse operation.

Signal contract:
  finished(TraceData) — emitted on successful parse.
  error(str)          — emitted on failure with a human-readable message.
"""

from __future__ import annotations

from PySide6.QtCore import QObject, QThread, Signal

from core.application.use_cases.load_trace import TraceLoadError, load_trace
from core.domain.models.trace import TraceData


class _LoadWorker(QObject):
    """Worker object that runs in a background QThread."""

    finished = Signal(object)   # TraceData
    error    = Signal(str)

    def __init__(self, path: str) -> None:
        super().__init__()
        self._path = path

    def run(self) -> None:
        try:
            td = load_trace(self._path)
            self.finished.emit(td)
        except TraceLoadError as exc:
            self.error.emit(str(exc))
        except Exception as exc:
            self.error.emit(f'Unexpected error loading trace:\n{exc}')


class TraceLoadThread:
    """
    Convenience wrapper that manages the QThread lifecycle for trace loading.

    Usage:
        loader = TraceLoadThread(path)
        loader.finished.connect(on_done)
        loader.error.connect(on_error)
        loader.start()
    """

    def __init__(self, path: str) -> None:
        self._thread = QThread()
        self._worker = _LoadWorker(path)
        self._worker.moveToThread(self._thread)

        self._thread.started.connect(self._worker.run)
        self._worker.finished.connect(self._thread.quit)
        self._worker.error.connect(self._thread.quit)

    @property
    def finished(self):
        return self._worker.finished

    @property
    def error(self):
        return self._worker.error

    def start(self) -> None:
        self._thread.start()

    def is_running(self) -> bool:
        return self._thread.isRunning()