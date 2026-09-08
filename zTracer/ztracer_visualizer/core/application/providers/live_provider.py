# SPDX-License-Identifier: Apache-2.0

"""
@file live_provider.py
@brief Live (real-time streaming) TraceProvider implementation.

Polls a CTF directory periodically using babeltrace2, decodes new events
incrementally, extends TraceData in-place, and emits provider signals so
the shared presentation layer can update its views without a full reload.

Architecture:
  LiveProvider
  ├── CtfStreamListener (QThread)  — runs babeltrace2, parses named events
  │     └── new_events(dict)  signal → LiveProvider._on_new_events()
  ├── QTimer (refresh_timer)       — triggers CtfStreamListener.poll() every N ms
  └── ThreadStateMachine           — processes scheduling events incrementally

Viewport modes (managed by TimelineViewModel, not this class):
  FOLLOW_LIVE  — viewport auto-scrolls to the latest timestamp
  PAUSE_INSPECT — viewport frozen; events continue buffering in background

Usage (from live/main.py):
    provider = LiveProvider(ctf_dir='ctf/', interval_s=2.0, parent=window)
    provider.trace_initialized.connect(window.on_trace_ready)
    provider.incremental_update.connect(window.on_incremental_update)
    provider.ranked_threads_updated.connect(window.on_threads_ranked)
    provider.start()
"""

from __future__ import annotations

import logging
import tempfile
import os
from pathlib import Path
from typing import Optional

from PySide6.QtCore import QObject, QTimer

from core.application.providers.base_provider import TraceProvider
from core.domain.models.trace import TraceData
from core.domain.parsers.strategies import build_trace_data
from core.domain.parsers.thread_state_machine import ThreadStateMachine
from core.infrastructure.streaming.ctf_stream_listener import CtfStreamListener

_log = logging.getLogger(__name__)

# Minimum refresh interval to avoid hammering babeltrace2
_MIN_INTERVAL_MS = 500


class LiveProvider(TraceProvider):
    """
    Live streaming trace provider.

    Lifecycle:
      1. :meth:`start` → starts :class:`CtfStreamListener` + refresh QTimer.
      2. Timer fires → :meth:`_poll` → CtfStreamListener decodes CTF directory.
      3. CtfStreamListener emits ``new_events(dict)`` with parsed event tuples.
      4. :meth:`_on_new_events` merges events into :attr:`_trace_data`.
      5. Emits :attr:`trace_initialized` on first batch, then
         :attr:`incremental_update` on subsequent batches.
      6. :meth:`stop` → stops timer and listener thread.
    """

    def __init__(
        self,
        ctf_dir: str,
        interval_s: float = 2.0,
        trace_txt_path: Optional[str] = None,
        parent: Optional[QObject] = None,
    ) -> None:
        super().__init__(parent)
        self._ctf_dir       = str(ctf_dir)
        self._interval_ms   = max(_MIN_INTERVAL_MS, int(interval_s * 1000))
        self._trace_txt     = trace_txt_path

        self._listener:     Optional[CtfStreamListener] = None
        self._timer:        Optional[QTimer]            = None
        self._thread_sm:    ThreadStateMachine          = ThreadStateMachine()
        self._initialized:  bool                        = False

        # Accumulated events dict — same schema as LineTokenizer output
        self._all_events: dict = self._empty_events()

        # Synthetic trace path for TraceData (used by workers that need a path)
        self._synthetic_path = os.path.join(self._ctf_dir, '_live_trace.txt')

    # ── TraceProvider interface ───────────────────────────────────────────────

    def start(self) -> None:
        """Start the CTF stream listener and the periodic refresh timer."""
        _log.info('LiveProvider.start: ctf_dir=%s interval=%dms',
                  self._ctf_dir, self._interval_ms)

        self._listener = CtfStreamListener(
            ctf_dir=self._ctf_dir,
            trace_txt_path=self._trace_txt,
            parent=self,
        )
        self._listener.new_events.connect(self._on_new_events)
        self._listener.bt2_not_found.connect(self._on_bt2_not_found)

        self._timer = QTimer(self)
        self._timer.setInterval(self._interval_ms)
        self._timer.timeout.connect(self._poll)
        self._timer.start()

        # Trigger an immediate first poll
        self._poll()

    def stop(self) -> None:
        """Stop the refresh timer and the listener thread."""
        if self._timer is not None:
            self._timer.stop()
            self._timer = None
        if self._listener is not None:
            self._listener.stop()
            self._listener = None
        _log.info('LiveProvider stopped')

    # ── Private helpers ───────────────────────────────────────────────────────

    def _poll(self) -> None:
        """Trigger one CTF decode cycle on the listener."""
        if self._listener is not None:
            self._listener.poll()

    def _on_new_events(self, new_events: dict) -> None:
        """
        Merge newly decoded events into the accumulated event store,
        rebuild TraceData, and emit the appropriate provider signal.

        List-valued keys are extended (appended).
        Dict-valued keys (_thread_names, _native_tid_to_name) are updated
        (merged) so the latest complete mapping is always available.
        """
        if not self._has_any_events(new_events):
            return

        # Merge new events into the accumulated store
        for key, value in new_events.items():
            if isinstance(value, dict):
                # Dict-valued keys: merge latest snapshot into accumulator
                if key in self._all_events and isinstance(self._all_events[key], dict):
                    self._all_events[key].update(value)
                else:
                    self._all_events[key] = dict(value)
            elif isinstance(value, list):
                if key in self._all_events and isinstance(self._all_events[key], list):
                    self._all_events[key].extend(value)
                else:
                    self._all_events[key] = list(value)

        # Rebuild TraceData from the full accumulated event set
        # build_trace_data is fast for small-to-medium traces; for very long
        # live runs a future optimisation can do incremental segment appending.
        try:
            trace_data = build_trace_data(self._synthetic_path, self._all_events)
        except Exception as exc:  # noqa: BLE001
            _log.warning('LiveProvider: build_trace_data failed: %s', exc)
            return

        self._trace_data = trace_data

        # Process new scheduling events through the state machine
        self._process_scheduling_events(new_events)

        if not self._initialized:
            self._initialized = True
            _log.debug('LiveProvider: first batch ready — emitting trace_initialized')
            self.trace_initialized.emit(trace_data)
        else:
            self.incremental_update.emit(trace_data, new_events)

        # Re-rank threads after every batch
        ranked = self._thread_sm.ranked_threads()
        if ranked:
            self.ranked_threads_updated.emit(ranked)

    def _process_scheduling_events(self, new_events: dict) -> None:
        """
        Feed new scheduling lines to the ThreadStateMachine incrementally.

        The state machine processes raw CTF text lines, so we reconstruct
        minimal synthetic lines from the structured event tuples.
        """
        # thread_switched_in / thread_switched_out / thread_sched_ready are
        # stored in the events dict by the CtfStreamListener as raw text lines
        # under the special key '_raw_sched_lines'.
        raw_lines = new_events.get('_raw_sched_lines', [])
        if not raw_lines:
            return

        first_ts_ns = getattr(self._thread_sm, '_first_ts_ns', None)
        for line in raw_lines:
            try:
                self._thread_sm.process_line(line, first_ts_ns)
                if first_ts_ns is None:
                    first_ts_ns = getattr(self._thread_sm, '_first_ts_ns', None)
            except Exception as exc:  # noqa: BLE001
                _log.debug('ThreadStateMachine.process_line error: %s', exc)

    def _on_bt2_not_found(self) -> None:
        self.error.emit(
            'babeltrace2 not found in PATH.\n'
            'Install with: sudo apt install babeltrace2'
        )

    @staticmethod
    def _has_any_events(events: dict) -> bool:
        return any(
            bool(v) for k, v in events.items()
            if k != '_raw_sched_lines' and isinstance(v, list)
        )

    @staticmethod
    def _empty_events() -> dict:
        """Return an empty event accumulator matching LineTokenizer schema.

        Must stay in sync with CtfStreamListener._empty_events() so that
        every key emitted by the listener has a corresponding accumulator
        slot in the provider.
        """
        return {
            # ── CPU / thread ──────────────────────────────────────────────────
            'perf_cpu_load':          [],
            'perf_thread_cpu':        [],
            'perf_migration':         [],
            'perf_thread_prio':       [],
            'perf_thread_exec':       [],
            'perf_thread_stack':      [],
            'perf_thread_util':       [],
            'perf_cpu_exec':          [],
            'perf_cpu_total':         [],
            'perf_cpu_inst':          [],
            'perf_sys_exec':          [],
            'perf_sys_util':          [],
            # ── Stack ─────────────────────────────────────────────────────────
            'perf_stack_alloc':       [],
            # ── Heap (aggregate) ──────────────────────────────────────────────
            'perf_heap_alloc':        [],
            'perf_heap_free':         [],
            'perf_heap_max':          [],
            # ── Heap (per-thread) ─────────────────────────────────────────────
            'perf_heap_tid_alloc':    [],
            'perf_heap_tid_free':     [],
            # ── Heap call-stack ───────────────────────────────────────────────
            'perf_heap_alloc_seq':    [],
            'perf_heap_cs':           [],
            'perf_cs_thread':         [],
            # ── Slab ──────────────────────────────────────────────────────────
            'perf_slab_used':         [],
            'perf_slab_free':         [],
            'perf_slab_max':          [],
            # ── Dynamic RAM ───────────────────────────────────────────────────
            'perf_ram_used':          [],
            'perf_ram_total':         [],
            # ── Physical RAM ──────────────────────────────────────────────────
            'perf_phys_ram':          [],
            # ── ROM / Flash ───────────────────────────────────────────────────
            'perf_rom_phys':          [],
            'perf_rom_image':         [],
            # ── MMU / memory protection ───────────────────────────────────────
            'perf_mmu_status':        [],
            'perf_guard_band_size':   [],   # canonical key (firmware emits _siz)
            # ── Virtual / physical address space ──────────────────────────────
            'perf_vas_pas':           [],
            # ── Demand paging ─────────────────────────────────────────────────
            'perf_page_faults':       [],
            'perf_page_evict':        [],
            'perf_page_frames':       [],
            # ── TID map ───────────────────────────────────────────────────────
            'perf_tid_map':           [],
            # ── Native scheduler events ───────────────────────────────────────
            'thread_switched_in':     [],
            'thread_switched_out':    [],
            'thread_sched_ready':     [],
            # ── Thread name mappings (dict-valued) ────────────────────────────
            '_thread_names':          {},
            '_native_tid_to_name':    {},
            # ── Heap profiler data (dict-valued) ──────────────────────────────
            '_alloc_callstacks':      {},
            '_thread_heap_peak':      {},
            '_seq_to_ptr':            {},
            # ── Raw scheduling lines for ThreadStateMachine ───────────────────
            '_raw_sched_lines':       [],
        }
