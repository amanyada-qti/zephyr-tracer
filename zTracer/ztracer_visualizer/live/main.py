#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0

"""
@file live/main.py
@brief Entry point for the zTracer Live Dashboard (real-time streaming mode).

Connects a LiveProvider (CTF streaming via babeltrace2) to the shared
PySide6 MainWindow. The UI is identical to the Post-Process Analyzer —
same timeline, thread states, memory dashboard, and heap profiler —
but driven by a real-time CTF stream instead of a static trace file.

Usage:
    python ztracer_visualizer/live/main.py --ctf ctf/
    python ztracer_visualizer/live/main.py --ctf ctf/ --interval 2.0

Prerequisites:
    pip install PySide6 pyelftools
    sudo apt install babeltrace2

Viewport modes (controlled via the toolbar):
    Follow Live   — viewport auto-scrolls to the latest timestamp
    Pause/Inspect — viewport frozen; events continue buffering in background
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

# ── PySide6 ───────────────────────────────────────────────────────────────────
from PySide6.QtWidgets import QApplication

# ── Core imports ──────────────────────────────────────────────────────────────
from core.presentation.screens.main_window import MainWindow
from core.application.providers.live_provider import LiveProvider


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description='zTracer Live Dashboard — real-time Zephyr RTOS trace viewer',
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
Dashboard layout (identical to Post-Process Analyzer):
  ┌─────────────────────────────────────────────────────────┐
  │  CPU Core Lanes  (context-switch timeline)              │
  │  CPU Load Curves (per-core utilization %)               │
  │  Thread State Lanes (Running / Ready / Blocked)         │
  │  Range Selection + Statistics                           │
  └─────────────────────────────────────────────────────────┘
  View → Memory Utilization  (stack / heap / slab / RAM)
  View → Heap Profiler        (allocation call-stacks)

Viewport modes:
  Follow Live   — auto-scrolls to the latest timestamp
  Pause/Inspect — frozen viewport; events buffer in background
        """,
    )
    parser.add_argument(
        '--ctf', default='ctf', metavar='DIR',
        help='CTF directory containing metadata + channel0_0  (default: ctf/)',
    )
    parser.add_argument(
        '--interval', '-i', type=float, default=2.0, metavar='SEC',
        help='Refresh interval in seconds  (default: 2.0, minimum: 0.5)',
    )
    parser.add_argument(
        '--trace-txt', '-t', default=None, metavar='PATH',
        help='Save raw babeltrace2 output to PATH on every refresh  (optional)',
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

    # Validate CTF directory
    ctf_path = Path(args.ctf)
    if not ctf_path.exists():
        print(f'ERROR: CTF directory not found: {args.ctf}')
        print(f'  Create it with: mkdir -p {args.ctf}')
        print(f'  Then copy CTF metadata: cp $ZEPHYR_BASE/subsys/tracing/ctf/tsdl/metadata {args.ctf}/')
        sys.exit(1)

    if not (ctf_path / 'metadata').exists():
        print(f'WARNING: {args.ctf}/metadata not found.')
        print(f'  Copy it with: cp $ZEPHYR_BASE/subsys/tracing/ctf/tsdl/metadata {args.ctf}/')

    print('=' * 72)
    print('  zTracer Live Dashboard')
    print('  Author : Aman Yadav (amanyada) — Qualcomm Inc.')
    print('=' * 72)
    print(f'  CTF dir   : {ctf_path.resolve()}/')
    print(f'  Interval  : {args.interval}s')
    if args.trace_txt:
        print(f'  Trace txt : {args.trace_txt}  (overwritten each refresh)')
    print()
    print('  Close the window or press Ctrl+C to stop.')
    print('=' * 72)

    app = QApplication(sys.argv)
    app.setApplicationName('zTracer Live Dashboard')
    app.setOrganizationName('Qualcomm')

    # Qt's event loop swallows KeyboardInterrupt inside QTimer callbacks;
    # route SIGINT through app.quit() for a clean exit on Ctrl+C.
    signal.signal(signal.SIGINT, lambda *_: app.quit())

    # Create the shared MainWindow in live mode:
    #   - EventsGrid omitted (no per-tick table overhead)
    #   - RangeSelectionSection omitted from TimelineCanvas
    #   - HeapProfiler shows only Tab 1 (Allocations)
    #   - Follow-Live and Pause/Inspect toolbar buttons added
    window = MainWindow(mode='live')
    window.setWindowTitle('zTracer Live Dashboard — Waiting for CTF data…')
    window.show()

    # Create the LiveProvider and wire it to the MainWindow
    provider = LiveProvider(
        ctf_dir=str(ctf_path.resolve()),
        interval_s=args.interval,
        trace_txt_path=args.trace_txt,
        parent=window,
    )
    window.connect_provider(provider)

    # Start streaming — first poll fires immediately
    provider.start()

    try:
        return app.exec()
    finally:
        provider.stop()


if __name__ == '__main__':
    sys.exit(main())