# zTracer System Analyzer

A high-performance, interactive trace analysis workspace for Zephyr RTOS systems.

Analyzes babeltrace2-decoded CTF trace files and live CTF streams to provide:
- CPU core timeline with context-switch visualization
- Per-CPU load curves
- Thread migration detection
- Memory utilization dashboards (heap, stack, slabs)
- Heap allocation profiling with call-stack symbolication
- CPU hot-function analysis
- Real-time live streaming dashboard

---

## Quick Start

### 1. Install dependencies

```bash
pip install PySide6 pyelftools
sudo apt install babeltrace2
```

### 2. Post-Process Analyzer (offline)

```bash
cd zTracer

# Primary: point at a ztrace/ folder (ztrace.bin + metadata, from trace_save).
# Decoding is pure Python (no babeltrace2 needed) and runs automatically;
# the decoded trace.txt is cached in ztrace/ and reused on later launches.
# Any *.elf in the same folder is auto-detected for symbolication.
python ztracer_visualizer/post_process/main.py ztrace/

# Legacy: an already babeltrace2-decoded trace.txt, or scripted use.
python ztracer_visualizer/post_process/main.py trace.txt
python ztracer_visualizer/post_process/main.py --file trace.txt --elf build/zephyr/zephyr.elf
```

### 3. Live Dashboard (real-time streaming)

```bash
cd zTracer
python ztracer_visualizer/live/main.py --ctf ctf/ --interval 2.0
```

---

## Input Format

**Post-process mode** accepts babeltrace2-decoded CTF trace files (`.txt`):

```bash
babeltrace2 ctf/ > trace.txt
```

**Live mode** reads directly from a CTF capture directory while QEMU is running.
It decodes `channel0_0` in-process via the same pure-Python `ctf_decoder` used
by post-process mode — `babeltrace2` is not required in the common case
(automatic fallback only). Not available in Live mode: Events Grid, Range
Selection, the Thread State Timeline, and the Heap Profiler window.

---

## Keyboard Shortcuts

| Key | Action |
|-----|--------|
| `W` / `↑` | Zoom in (2×) |
| `S` / `↓` | Zoom out (2×) |
| `A` / `←` | Pan left 20% |
| `D` / `→` | Pan right 20% |
| `F` | Fit to full trace |
| `Home` | Jump to trace start |
| `End` | Jump to trace end |
| `Scroll ↑` | Zoom in (cursor-centred) |
| `Scroll ↓` | Zoom out (cursor-centred) |
| `Shift+Click` | Place / remove flag marker |
| `Ctrl+Shift+F` | Clear all flag markers |
| `Ctrl+O` | Open trace file |

Live mode adds:

| Button | Action |
|--------|--------|
| `▶ Follow Live` | Auto-scroll viewport to latest timestamp |
| `⏸ Pause` | Freeze viewport; events continue buffering |

---

## Architecture

```
ztracer_visualizer/
├── live/                    # Live Dashboard entry point
│   └── main.py              # python live/main.py --ctf ctf/ --interval 2.0
├── post_process/            # Post-Process Analyzer entry point
│   └── main.py              # python post_process/main.py trace.txt
├── requirements.txt
└── core/                    # Shared Clean Architecture layers
    ├── domain/              # Pure business logic (no UI dependencies)
    │   ├── models/          # Segment, TraceData, AllocRecord, WorkspaceState
    │   ├── parsers/         # CTF line tokenizer + segment-building strategies
    │   └── analytics/       # HeapReplayer, ExecutionProfiler
    ├── application/         # Use cases, services, and providers
    │   ├── providers/       # AnalyzerProvider, BaseProvider, LiveProvider
    │   ├── services/        # LayoutManager (SSoT workspace state)
    │   └── use_cases/       # LoadTrace, SaveLayout, ResetLayout
    ├── infrastructure/      # I/O adapters
    │   ├── storage/         # JSON workspace layout persistence
    │   ├── streaming/       # CtfStreamListener (live babeltrace2 polling)
    │   ├── symbol_resolver/ # ELF symbolication (pyelftools + addr2line)
    │   └── workers/         # Background QThread workers
    ├── presentation/        # PySide6 UI
    │   ├── themes/          # Global color palette and dimension constants
    │   ├── viewmodels/      # Reactive ViewModels (Timeline, Layout)
    │   └── screens/         # Main window + all dockable panel components
    └── tests/               # Unit and integration tests
        ├── domain/
        └── application/
```

---

## Running Tests

```bash
cd zTracer/ztracer_visualizer
python core/tests/domain/test_parsers.py -v
python core/tests/domain/test_analytics.py -v
python core/tests/domain/test_thread_state.py -v
python core/tests/domain/test_call_chain_ledger.py -v
python core/tests/domain/test_live_fixes.py -v
python core/tests/application/test_layout_manager.py -v
```

---

## Author

Aman Yadav — Qualcomm Inc.