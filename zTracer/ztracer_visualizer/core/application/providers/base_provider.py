# SPDX-License-Identifier: Apache-2.0

"""
@file base_provider.py
@brief Abstract TraceProvider base class for the unified zTracer architecture.

Both AnalyzerProvider (offline) and LiveProvider (streaming) implement this
interface. MainWindow and the ViewModels interact with providers only
through this abstraction (TraceProvider), never referencing a concrete
provider class.  A concrete provider is still imported and instantiated once,
by the entry-point script that selects the mode (post_process/main.py uses
the file-loading path directly; live/main.py constructs a LiveProvider and
passes it to MainWindow.connect_provider()) — that composition-root wiring is
expected and does not violate the abstraction.

Signal contract:
  trace_initialized(TraceData)
      Fired once when a complete (or initial) TraceData snapshot is ready.
      Offline: fired after the full trace file is parsed.
      Live:    fired after the first CTF batch is decoded.

  incremental_update(TraceData, dict)
      Fired when new events arrive and TraceData has been extended in-place.
      Offline: never fired (data is static after trace_initialized).
      Live:    fired on every refresh tick that produced new events.
      The second argument is the dict of *new* events added in this tick.

  ranked_threads_updated(list)
      Fired when the thread ranking (by cumulative READY wait time) changes.
      Offline: fired once after ThreadStateWorker finishes.
      Live:    fired periodically as new scheduling events arrive.

  symbols_resolved(dict)
      Fired when a batch of PC → symbol-name mappings is ready.
      Both modes: fired by SymbolResolverWorker after addr2line completes.

  error(str)
      Fired when a non-recoverable error occurs during loading or streaming.
"""

from __future__ import annotations

from typing import Optional

from PySide6.QtCore import QObject, Signal

from core.domain.models.trace import TraceData


class TraceProvider(QObject):
    """
    Abstract base class for all trace data providers.

    Subclasses must implement :meth:`start` and :meth:`stop`.
    They emit the signals defined here to drive the shared presentation layer.
    """

    # ── Signals ───────────────────────────────────────────────────────────────
    trace_initialized    = Signal(object)   # TraceData
    incremental_update   = Signal(object, dict)  # TraceData, new_events
    ranked_threads_updated = Signal(list)
    symbols_resolved     = Signal(dict)     # {pc_int: symbol_str}
    error                = Signal(str)

    def __init__(self, parent: Optional[QObject] = None) -> None:
        super().__init__(parent)
        self._trace_data: Optional[TraceData] = None

    # ── Public API ────────────────────────────────────────────────────────────

    @property
    def trace_data(self) -> Optional[TraceData]:
        """The most recent TraceData snapshot (None before first load)."""
        return self._trace_data

    def start(self) -> None:
        """
        Begin data loading or stream monitoring.

        Offline providers start a one-shot background worker.
        Live providers start a periodic polling timer and streaming worker.
        """
        raise NotImplementedError(f'{type(self).__name__}.start() not implemented')

    def stop(self) -> None:
        """
        Stop all background worker threads and timers.

        Must be safe to call multiple times and before :meth:`start`.
        """
        raise NotImplementedError(f'{type(self).__name__}.stop() not implemented')

    def request_symbol_resolution(self, elf_path: str, pcs: list) -> None:
        """
        Trigger asynchronous symbol resolution for the given PC addresses.

        Emits :attr:`symbols_resolved` when complete.
        Default implementation is a no-op; override in providers that support ELF.
        """