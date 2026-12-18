# Copyright (c) 2024 Qualcomm Innovation Center, Inc. All rights reserved.
# SPDX-License-Identifier: BSD-3-Clause-Clear

"""
@file load_trace.py
@brief Trace loading use case — orchestrates file parsing and domain model construction.

This use case coordinates:
  1. File tokenization via the line_tokenizer.
  2. Segment construction via the strategy selector.
  3. Validation that the trace contains usable scheduling events.

Designed to run inside a background worker thread (QThread/QRunnable) to
keep the GUI thread free for user interaction.
"""

from __future__ import annotations

from pathlib import Path
from typing import Optional

from core.domain.parsers.line_tokenizer import tokenize_trace_file
from core.domain.parsers.strategies import build_trace_data
from core.domain.models.trace import TraceData


class TraceLoadError(RuntimeError):
    """Raised when a trace file cannot be loaded or contains no usable events."""


def load_trace(path: str) -> TraceData:
    """
    Parse a decoded trace.txt file and return a structured TraceData.

    The trace.txt may have been produced by either the pure-Python CTF
    decoder (core.infrastructure.ctf_decoder, the default path used by
    post_process/main.py for ztrace/ folders) or by the legacy babeltrace2
    CLI (--file/positional trace.txt mode) — both produce the same line
    format consumed by line_tokenizer.

    Raises:
        TraceLoadError: If the file cannot be read or contains no usable events.
    """
    if not Path(path).is_file():
        raise TraceLoadError(f'File not found: {path}')

    # Step 1: Tokenize the raw text file into an event dictionary
    events = tokenize_trace_file(path)

    # Step 2: Validate that the trace contains at least one usable event source
    has_probe_events  = bool(events.get('perf_thread_cpu'))
    has_native_events = bool(
        events.get('thread_switched_in') or
        events.get('thread_switched_out')
    )

    if not has_probe_events and not has_native_events:
        raise TraceLoadError(
            f'No thread scheduling events found in:\n{path}\n\n'
            'The trace file appears to be empty or not a valid\n'
            'decoded CTF trace.\n\n'
            'Expected at least one of:\n'
            '  • perf_thread_cpu  (probe enabled)\n'
            '  • thread_switched_in/out  (native Zephyr CTF events)\n\n'
            'Ensure CTF tracing is enabled and the trace was decoded\n'
            '(via the ztrace/ folder auto-decode path, or babeltrace2).'
        )

    # Step 3: Build the structured TraceData domain model
    trace_data = build_trace_data(path, events)
    return trace_data