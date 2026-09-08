# SPDX-License-Identifier: Apache-2.0

"""
@file thread_state_worker.py
@brief Asynchronous background worker for thread state parsing.

Streams the trace file in 50,000-line chunks on a dedicated QThread,
feeds each line into ThreadStateMachine, and emits progressive updates
to the ViewModel without blocking the main Qt event loop.

Pipeline:
    [Disk: trace.txt]
        └──> [ThreadStateWorker (QThread)]
                 ├── Reads 50k-line chunks
                 ├── Feeds lines to ThreadStateMachine
                 ├── Emits chunk_ready(audit_slice) progressively
                 └── Emits finished(ranked_threads) when done

Top-10 ranking is computed here — in the background thread — immediately
after all lines are processed, so the ViewModel receives a pre-sorted list
and never needs to block the main event loop for ranking calculations.
"""

from __future__ import annotations

import re
from typing import List

from PySide6.QtCore import QThread, Signal

from core.domain.parsers.thread_state_machine import ThreadStateMachine, _LINE_RE, _parse_ts_ns

# ── Chunk size ────────────────────────────────────────────────────────────────
# 50,000 lines per chunk balances memory pressure against UI update frequency.
# At ~100 bytes/line this is ~5 MB per chunk — well within L3 cache on modern CPUs.
_CHUNK_SIZE = 50_000


class ThreadStateWorker(QThread):
    """
    Background QThread that parses a CTF trace file and drives the
    ThreadStateMachine.

    Signals:
        chunk_ready(audit_slice):
            Emitted after each 50k-line chunk.  audit_slice is a list of
            Transition objects from the latest chunk, allowing the UI to
            update the audit log table progressively.

        finished(ranked_threads):
            Emitted once when the entire file has been parsed.
            ranked_threads is a list of dicts pre-sorted by cumulative
            READY wait time:
                [{'tid': int, 'name': str, 'ready_time': float}, ...]
            The ViewModel uses this to initialize the 10 active lane slots.

        progress(pct):
            Integer 0–100 progress percentage for a progress bar.

        error(message):
            Emitted if the file cannot be opened or a fatal parse error occurs.
    """

    chunk_ready = Signal(list)   # List[Transition]
    finished    = Signal(list)   # List[dict] — pre-sorted ranked threads
    progress    = Signal(int)    # 0–100
    error       = Signal(str)

    def __init__(self, file_path: str, sm: ThreadStateMachine, parent=None):
        super().__init__(parent)
        self._path = file_path
        self._sm   = sm

    # ── QThread entry point ───────────────────────────────────────────────────

    def run(self) -> None:
        """
        Main worker loop.  Runs entirely on the background thread.
        Never touches any Qt widget or GUI object.
        """
        sm = self._sm

        try:
            file_size = self._file_size()
        except OSError as exc:
            self.error.emit(f'Cannot open trace file: {exc}')
            return

        first_ts_ns: int = 0
        first_ts_found   = False
        bytes_read       = 0
        chunk_audit_buf: list = []
        audit_start_idx  = 0

        try:
            with open(self._path, 'r', encoding='utf-8', errors='replace') as fh:
                line_count = 0

                for line in fh:
                    bytes_read += len(line.encode('utf-8', errors='replace'))

                    # Determine first_ts_ns from the very first parseable line
                    if not first_ts_found:
                        m = _LINE_RE.match(line.strip())
                        if m:
                            first_ts_ns   = _parse_ts_ns(m.group(1))
                            first_ts_found = True

                    # Feed line into the pure-domain state machine
                    sm.process_line(line, first_ts_ns)

                    line_count += 1

                    # Emit chunk every _CHUNK_SIZE lines
                    if line_count % _CHUNK_SIZE == 0:
                        # Slice only the new transitions added in this chunk
                        new_transitions = sm.audit_log[audit_start_idx:]
                        audit_start_idx = len(sm.audit_log)
                        self.chunk_ready.emit(list(new_transitions))

                        # Emit progress percentage
                        if file_size > 0:
                            pct = min(99, int(bytes_read / file_size * 100))
                            self.progress.emit(pct)

                # Emit any remaining transitions in the final partial chunk
                remaining = sm.audit_log[audit_start_idx:]
                if remaining:
                    self.chunk_ready.emit(list(remaining))

        except OSError as exc:
            self.error.emit(f'Read error: {exc}')
            return

        # ── Pre-compute Top-N ranking in the background thread ────────────────
        # This is the optimal phase: all segments are finalized, no UI is
        # blocked, and the ViewModel receives a ready-to-use sorted list.
        ranked = sm.ranked_threads()

        self.progress.emit(100)
        self.finished.emit(ranked)

    # ── Helpers ───────────────────────────────────────────────────────────────

    def _file_size(self) -> int:
        """Return file size in bytes, or 0 if unavailable."""
        import os
        try:
            return os.path.getsize(self._path)
        except OSError:
            return 0