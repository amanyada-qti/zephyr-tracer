#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0

"""
@file post_process/main.py
@brief Entry point for the zTracer Post-Process Analyzer (offline mode).

Two input modes:

  1. ztrace/ folder (primary, fully automated — no separate script, no
     babeltrace2 on either platform):
         ztracer_viewer ztrace/
     The folder must contain ztrace.bin + sibling 'metadata' (both written
     automatically by trace_save on-target); an *.elf in the same folder is
     auto-detected for symbol resolution.  Decoding uses the validated
     pure-Python CTF decoder (core.infrastructure.ctf_decoder, 0-diff vs
     babeltrace2) in-process.  A cached trace.txt next to ztrace.bin is
     reused unless ztrace.bin is newer, so repeat launches skip re-decoding.

  2. Legacy --file/--elf (retained for compatibility / scripted use):
         ztracer_viewer --file trace.txt --elf zephyr.elf
     Also accepts an already-decoded trace.txt as the positional argument.

Usage:
    ztracer_viewer ztrace/
    ztracer_viewer --file trace.txt --elf zephyr.elf
    ztracer_viewer trace.txt
"""

import sys
import os
import signal
import argparse
import logging
from pathlib import Path

# ── Ensure ztracer_analyzer/ is on sys.path so 'core.' imports resolve ────────
_ANALYZER_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ANALYZER_ROOT not in sys.path:
    sys.path.insert(0, _ANALYZER_ROOT)

# ── Configure logging ─────────────────────────────────────────────────────────
logging.basicConfig(
    level=logging.WARNING,
    format='%(levelname)s  %(name)s  %(message)s',
)
log = logging.getLogger(__name__)

# ── PySide6 ───────────────────────────────────────────────────────────────────
from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QApplication, QMessageBox

# ── Core imports ──────────────────────────────────────────────────────────────
from core.presentation.screens.main_window import MainWindow
from core.infrastructure.ctf_decoder import (
    resolve_ztrace_dir, decode_to_file, CtfDecodeError,
)


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description='zTracer Post-Process Analyzer — offline trace viewer',
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=__doc__,
    )
    parser.add_argument(
        'trace_file', nargs='?',
        help='Path to a ztrace/ folder (ztrace.bin + metadata, auto-decoded), '
             'OR a babeltrace2/already-decoded trace.txt file',
    )
    parser.add_argument(
        '--file', metavar='PATH', dest='file_flag',
        help='Path to trace file  [alias for positional argument, legacy mode]',
    )
    parser.add_argument(
        '--elf', metavar='PATH',
        help='Path to zephyr.elf for call-stack symbol resolution '
             '(auto-detected if omitted and a ztrace/ folder is given)',
    )
    parser.add_argument(
        '--debug', action='store_true',
        help='Enable debug logging',
    )
    return parser.parse_args()


def _resolve_input(raw_path: str) -> 'tuple[str, str | None]':
    """
    Decide how to interpret the user-supplied path and return
    (trace_txt_path, elf_path_or_None).

    - A directory, or a path ending in .bin: treated as a ztrace/ folder —
      decoded in-process via ctf_decoder (cached trace.txt reused if
      ztrace.bin hasn't changed since).
    - Anything else (a .txt file, or any file that isn't .bin): treated as
      an already-decoded trace.txt, used as-is (legacy mode).
    """
    abs_path = os.path.abspath(raw_path)
    is_ztrace_input = os.path.isdir(abs_path) or abs_path.lower().endswith('.bin')

    if not is_ztrace_input:
        # Legacy mode: positional/--file argument is already a trace.txt.
        return abs_path, None

    inputs = resolve_ztrace_dir(abs_path)
    out_path = os.path.join(inputs.ztrace_dir, 'trace.txt')

    needs_decode = (
        not os.path.isfile(out_path)
        or os.path.getmtime(inputs.bin_path) > os.path.getmtime(out_path)
    )
    if needs_decode:
        log.info('Decoding %s -> %s', inputs.bin_path, out_path)
        n = decode_to_file(inputs.bin_path, inputs.metadata_path, out_path)
        log.info('Decoded %d events', n)
    else:
        log.info('Reusing cached decode: %s', out_path)

    return out_path, inputs.elf_path


def main() -> int:
    args = _parse_args()

    if args.debug:
        logging.getLogger().setLevel(logging.DEBUG)

    app = QApplication(sys.argv)
    app.setApplicationName('zTracer Post-Process Analyzer')
    app.setOrganizationName('Qualcomm')

    # Qt's event loop only processes SIGINT when Python bytecode runs; a
    # periodic no-op timer plus an app.quit() handler ensures Ctrl+C exits
    # immediately and cleanly instead of raising inside a Qt virtual override.
    signal.signal(signal.SIGINT, lambda *_: app.quit())
    _sigint_timer = QTimer()
    _sigint_timer.timeout.connect(lambda: None)
    _sigint_timer.start(200)

    window = MainWindow()
    window.show()

    # --file takes priority over positional argument (legacy precedence)
    raw_path = args.file_flag or args.trace_file
    if raw_path:
        try:
            trace_path, auto_elf = _resolve_input(raw_path)
        except CtfDecodeError as e:
            QMessageBox.critical(window, 'Decode Error', str(e))
            return 1

        window.load_file(trace_path)

        # Explicit --elf always wins; otherwise use the one auto-detected
        # alongside ztrace.bin, if any.
        elf_path = args.elf or auto_elf
        if elf_path:
            window.set_elf_path(str(Path(elf_path).resolve()))

    return app.exec()


if __name__ == '__main__':
    sys.exit(main())