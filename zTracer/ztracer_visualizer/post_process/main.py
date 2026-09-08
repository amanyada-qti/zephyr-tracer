#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0

"""
@file post_process/main.py
@brief Entry point for the zTracer Post-Process Analyzer (offline mode).

Loads a static babeltrace2-decoded trace file and opens the full
interactive PySide6 dashboard (timeline, thread states, memory, heap).

Usage:
    python ztracer_visualizer/ztracer_analyzer/post_process/main.py [trace.txt]
    python ztracer_visualizer/ztracer_analyzer/post_process/main.py --file trace.txt --elf zephyr.elf

This entry point is functionally identical to the legacy main.py at the
ztracer_analyzer/ root, but imports from the unified core/ package.
"""

import sys
import os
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

# ── PySide6 ───────────────────────────────────────────────────────────────────
from PySide6.QtWidgets import QApplication

# ── Core imports ──────────────────────────────────────────────────────────────
from core.presentation.screens.main_window import MainWindow


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description='zTracer Post-Process Analyzer — offline trace viewer',
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument(
        'trace_file', nargs='?',
        help='Path to babeltrace2-decoded trace file (.txt)',
    )
    parser.add_argument(
        '--file', metavar='PATH', dest='file_flag',
        help='Path to trace file  [alias for positional argument]',
    )
    parser.add_argument(
        '--elf', metavar='PATH',
        help='Path to zephyr.elf for call-stack symbol resolution',
    )
    parser.add_argument(
        '--debug', action='store_true',
        help='Enable debug logging',
    )
    return parser.parse_args()


def main() -> int:
    args = _parse_args()

    if args.debug:
        logging.getLogger().setLevel(logging.DEBUG)

    app = QApplication(sys.argv)
    app.setApplicationName('zTracer Post-Process Analyzer')
    app.setOrganizationName('Qualcomm')

    window = MainWindow()
    window.show()

    # --file takes priority over positional argument
    trace_path = args.file_flag or args.trace_file
    if trace_path:
        window.load_file(str(Path(trace_path).resolve()))

    if args.elf:
        window.set_elf_path(str(Path(args.elf).resolve()))

    return app.exec()


if __name__ == '__main__':
    sys.exit(main())