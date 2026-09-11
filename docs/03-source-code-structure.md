<!-- SPDX-License-Identifier: Apache-2.0 -->

# 3. Source Code Structure

---

## Table of Contents

1. [Repository Root](#31-repository-root)
2. [zTracer/ — Firmware and Visualizer Root](#32-ztracer--firmware-and-visualizer-root)
3. [ztracer_probe/ — Firmware Probe](#33-ztracer_probe--firmware-probe)
4. [ztracer_visualizer/ — Visualizer Root](#34-ztracer_visualizer--visualizer-root)
5. [core/domain/ — Domain Layer](#35-coredomain--domain-layer)
6. [core/application/ — Application Layer](#36-coreapplication--application-layer)
7. [core/infrastructure/ — Infrastructure Layer](#37-coreinfrastructure--infrastructure-layer)
8. [core/presentation/ — Presentation Layer](#38-corepresentation--presentation-layer)
9. [core/tests/ — Test Suite](#39-coretests--test-suite)
10. [dummy_apps/ — Demo Applications](#310-dummy_apps--demo-applications)
11. [Ownership and Modification Guidelines](#311-ownership-and-modification-guidelines)

---

## 3.1 Repository Root

```
ztracer/                        ← Workspace root (west workspace)
├── zTracer/                    ← zTracer firmware + visualizer
├── dummy_apps/                 ← Demo Zephyr applications
├── docs/                       ← AI agent guidelines and task context
├── README.md                   ← Project README
├── CONTRIBUTING.md             ← Contribution guidelines
├── CODE-OF-CONDUCT.md          ← Code of conduct
└── SECURITY.md                 ← Security policy
```

| Directory | Purpose | Ownership | Modify? |
|-----------|---------|-----------|---------|
| `zTracer/` | All zTracer source code | zTracer team | ✅ Yes |
| `dummy_apps/` | Demo Zephyr applications for testing | zTracer team | ✅ Yes |
| `docs/` | AI agent guidelines | zTracer team | ✅ Yes |

---

## 3.2 zTracer/ — Firmware and Visualizer Root

```
zTracer/
├── main.c                      ← Firmware entry point (Zephyr app_main)
├── prj.conf                    ← Active Kconfig configuration
├── Kconfig                     ← Kconfig option definitions
├── CMakeLists.txt              ← Zephyr CMake build file
├── README.md                   ← zTracer README
├── SETUP.md                    ← Environment setup guide
├── trace.txt                   ← Sample babeltrace2-decoded trace (for testing)
├── boards/                     ← Board-specific overlays
├── ctf/                        ← CTF trace capture directory (gitignored)
│   ├── metadata                ← CTF metadata (TSDL schema)
│   └── channel0_0              ← Raw CTF binary stream
├── zephyr_patches/             ← Kernel patches (apply once)
│   └── ztracer_ctf_changes.patch
├── ztracer_probe/              ← Firmware probe (C source)
└── ztracer_visualizer/         ← Python visualizer
```

### Key Files

| File | Purpose | When to Read |
|------|---------|--------------|
| `prj.conf` | All active Kconfig options for the firmware build | Always — defines probe behavior |
| `main.c` | Firmware entry point; starts the probe service | Firmware tasks only |
| `CMakeLists.txt` | CMake build configuration | Firmware build tasks |
| `Kconfig` | Kconfig option definitions | Adding new probe options |
| `trace.txt` | Sample trace for visualizer testing | Visualizer development |
| `SETUP.md` | Step-by-step environment setup | Onboarding |

### prj.conf — Active Kconfig Options

```kconfig
# Zephyr tracing subsystem
CONFIG_TRACING=y
CONFIG_TRACING_CTF=y

# zTracer probe
CONFIG_ZTRACER_PROBE=y
CONFIG_ZTRACER_PROBE_MOD_PERIOD_MS=2000   # Sampling period (ms)

# SMP configuration
CONFIG_SMP=y
CONFIG_MP_MAX_NUM_CPUS=3                  # Number of CPU cores

# Memory features
CONFIG_HEAP_MEM_POOL_SIZE=65536
CONFIG_THREAD_STACK_INFO=y
CONFIG_THREAD_MONITOR=y
```

---

## 3.3 ztracer_probe/ — Firmware Probe

```
ztracer_probe/
├── Kconfig                     ← Probe-specific Kconfig options
├── CMakeLists.txt              ← Probe CMake build
├── ztracer_probe.c             ← Main probe service (periodic sampling)
├── ztracer_probe.h             ← Public probe API
├── ztracer_heap.c              ← Heap allocation tracking hooks
├── ztracer_heap.h              ← Heap tracking API
├── ztracer_callstack.c         ← Call-stack sampling
└── ztracer_callstack.h         ← Call-stack API
```

| File | Purpose | Ownership |
|------|---------|-----------|
| `ztracer_probe.c` | Main background service thread; periodic `perf_*` event emission | Firmware team |
| `ztracer_probe.h` | Public API: `ztracer_probe_start()`, `ztracer_probe_stop()` | Firmware team |
| `ztracer_heap.c` | Hooks into Zephyr heap allocator; emits `perf_heap_tid_alloc/free` | Firmware team |
| `ztracer_callstack.c` | Periodic call-stack sampling; emits `perf_cs_thread` events | Firmware team |
| `Kconfig` | `CONFIG_ZTRACER_PROBE_*` option definitions | Firmware team |

### Probe Kconfig Options

| Option | Default | Description |
|--------|---------|-------------|
| `CONFIG_ZTRACER_PROBE` | `n` | Enable the zTracer probe service |
| `CONFIG_ZTRACER_PROBE_MOD_PERIOD_MS` | `2000` | Sampling period in milliseconds |
| `CONFIG_ZTRACER_PROBE_STACK_SIZE` | `2048` | Probe thread stack size |
| `CONFIG_ZTRACER_PROBE_PRIORITY` | `14` | Probe thread priority (lowest = highest number) |

---

## 3.4 ztracer_visualizer/ — Visualizer Root

```
ztracer_visualizer/
├── requirements.txt            ← Python dependencies
├── live/                       ← Live streaming mode entry point
│   ├── __init__.py
│   └── main.py                 ← Live Dashboard entry point
├── post_process/               ← Post-process mode entry point
│   ├── __init__.py
│   └── main.py                 ← Post-Process Analyzer entry point
└── core/                       ← Unified shared package (all modes)
    ├── __init__.py
    ├── domain/
    ├── application/
    ├── infrastructure/
    ├── presentation/
    └── tests/
```

| Directory | Purpose | Ownership |
|-----------|---------|-----------|
| `live/` | Live streaming mode launcher | Visualizer team |
| `post_process/` | Post-process mode launcher | Visualizer team |
| `core/` | Shared domain, application, infrastructure, presentation | Visualizer team |

### Entry Points

| Entry Point | Command | Mode |
|-------------|---------|------|
| `post_process/main.py` | `python post_process/main.py trace.txt` | Post-process (offline) |
| `post_process/main.py` | `python post_process/main.py --file trace.txt --elf build/zephyr/zephyr.elf` | Post-process with symbols |
| `live/main.py` | `python live/main.py --ctf ctf/ --interval 2.0` | Live streaming |

---

## 3.5 core/domain/ — Domain Layer

**Rule:** Pure Python. No PySide6, no subprocess, no file I/O, no infrastructure imports.
**Test coverage:** 68 unit tests across 3 test files.

```
core/domain/
├── __init__.py
├── models/
│   ├── __init__.py
│   ├── trace.py                ← TraceData, Segment, thread_color()
│   ├── thread_state.py         ← STATE_*, StateSegment, Transition, BLOCKING_EVENTS
│   └── layout_state.py         ← WorkspaceState, PanelConfig, DEFAULT_WORKSPACE_STATE
├── parsers/
│   ├── __init__.py
│   ├── line_tokenizer.py       ← CTF text → events dict
│   ├── strategies.py           ← build_trace_data() — 6 strategies
│   └── thread_state_machine.py ← CTF events → StateSegment timelines
└── analytics/
    ├── __init__.py
    ├── execution_profiler.py   ← hot_functions(), thread_callstack_samples()
    └── heap_replayer.py        ← Per-thread outstanding heap bytes timeline
```

### models/trace.py

**Purpose:** Central domain model. All parsed trace data lives here.

| Class / Function | Description |
|-----------------|-------------|
| `Segment` | Single thread execution block on a CPU core. `__slots__` for memory efficiency. |
| `TraceData` | Complete parsed trace dataset. Contains `segments`, `cpu_segments`, `thread_name_map`, `events`, `total_duration`. |
| `thread_color(idx)` | **Canonical** golden-angle HSL color generator. All consumers import from here. |
| `TraceData.query_segments_in_range(t0, t1)` | Binary search viewport query. O(log N + K). |
| `TraceData.cpu_avg_load(cpu_id)` | Average CPU load for a core over the full trace. |
| `TraceData.thread_latest_util(tidx)` | Most recent utilization percentage for a thread. |
| `TraceData.heap_alloc_at_ts(ts)` | Most recent heap allocation bytes at or before timestamp. |
| `TraceData.hot_functions(...)` | Delegator to `ExecutionProfiler.hot_functions()`. |

**Critical invariant:** `TraceData.segments` must be sorted by `start_time`. The binary
search in `query_segments_in_range` depends on this ordering.

### models/thread_state.py

**Purpose:** Thread state machine constants and data structures.

| Symbol | Type | Value | Description |
|--------|------|-------|-------------|
| `STATE_BLOCKED` | `int` | `0` | Thread waiting (mutex, semaphore, sleep) |
| `STATE_READY` | `int` | `1` | Thread runnable but not scheduled |
| `STATE_RUNNING` | `int` | `2` | Thread executing on a CPU core |
| `BLOCKING_EVENTS` | `frozenset` | `{'mutex_lock_blocking', 'semaphore_take_blocking', 'thread_sched_pend', 'k_sleep_enter'}` | Events that transition a thread to BLOCKED |
| `StateSegment` | `dataclass` | — | Non-overlapping time interval with state and cause |
| `Transition` | `dataclass` | — | Audit log entry for state machine transitions |

### parsers/line_tokenizer.py

**Purpose:** Streaming CTF text parser. Converts babeltrace2 output to a structured dict.

**Key design:** Reads the file in 1 MB chunks (never fully loaded into memory). Multi-line
babeltrace2 field blocks are merged on-the-fly. Memory footprint is constant at ~50 MB
regardless of trace file size (1–5 GB).

**Output dict keys:**

| Key | Type | Content |
|-----|------|---------|
| `thread_switched_in` | `list` | `[(ts, tid_32, cpu_id), ...]` |
| `thread_switched_out` | `list` | `[(ts, tid_32, cpu_id), ...]` |
| `perf_cpu_load` | `list` | `[(ts, cpu_id, load_pct), ...]` |
| `perf_tid_map` | `list` | `[(ts, thread_idx, tid_32), ...]` |
| `perf_thread_stack` | `list` | `[(ts, thread_idx, stack_bytes), ...]` |
| `perf_heap_tid_alloc` | `list` | `[(ts, tid_32, bytes), ...]` |
| `perf_cs_thread` | `list` | `[(ts, thread_idx, depth, pc), ...]` |
| `_thread_names` | `dict` | `{thread_idx: name_str}` |
| `_native_tid_to_name` | `dict` | `{tid_32: name_str}` |
| `_alloc_callstacks` | `dict` | `{seq: {'ts', 'tid', 'size', 'frames'}}` |
| `_thread_heap_peak` | `dict` | `{tid_32: peak_bytes}` |

### parsers/strategies.py

**Purpose:** Segment-building state machines. Selects the best available strategy.

| Strategy | Condition | Quality |
|----------|-----------|---------|
| **1** | `native_in` + `native_out` + `perf_tid_map` + CPU IDs | ✅ Best — true per-core lanes |
| **2** | `native_in` + `native_out` + CPU IDs (no probe) | ✅ Good — per-core, no thread names from probe |
| **3** | `perf_thread_cpu` polling events | ⚠️ Approximate — polling granularity |
| **4** | `native_in` + `native_out` + `perf_tid_map` (no CPU IDs) | ⚠️ No per-core attribution |
| **5** | `native_in` + `native_out` only | ⚠️ Minimal — no probe, no CPU IDs |
| **6** | No usable events | ❌ Empty result |

**Key constant:** `NUM_CPUS = 3` — number of CPU cores. Update this when changing the
SMP configuration.

### parsers/thread_state_machine.py

**Purpose:** Processes CTF events line-by-line to build per-thread state timelines.

**State transition rules:**

| Event | Rule | New State |
|-------|------|-----------|
| `k_sleep_enter` (or any `BLOCKING_EVENTS`) | Rule 0 | Stored in `pending_blocking_event` register |
| `thread_sched_ready` | Rule 1 | `READY` |
| `thread_switched_in` | Rule 2 | `RUNNING` |
| `thread_switched_out` + pending event | Rule 3a | `BLOCKED` |
| `thread_switched_out` + no pending event | Rule 3b | `READY` |

### analytics/execution_profiler.py

**Purpose:** Pure-domain CPU profiling algorithms.

| Method | Signature | Description |
|--------|-----------|-------------|
| `hot_functions` | `(thread_idx=None, exclusive=False, top_n=20)` | Returns `[(pc, count)]` sorted by frequency |
| `thread_callstack_samples` | `(thread_idx: int)` | Returns `[(ts, [pc0, pc1, ...])]` grouped samples |
| `active_thread_indices` | `()` | Sorted list of thread indices with call-stack data |
| `cpu_time_by_thread` | `()` | `{thread_idx: exclusive_sample_count}` |

### analytics/heap_replayer.py

**Purpose:** Reconstructs per-thread outstanding heap bytes timeline from alloc/free events.

```python
HeapReplayer.build_timeline(alloc_events, tid=None) -> List[Tuple[float, int]]
```

**Algorithm:** Replay alloc/free events chronologically. Maintain running `current_bytes`.
Never goes below 0. Track `peak_bytes`. Emit `(ts, current_bytes)` at each event.

---

## 3.6 core/application/ — Application Layer

**Rule:** Orchestrates domain objects. No UI imports.

```
core/application/
├── __init__.py
├── providers/
│   ├── __init__.py
│   ├── trace_provider.py       ← TraceProvider (post-process data source)
│   ├── analyzer_provider.py    ← AnalyzerProvider
│   └── live_provider.py        ← LiveProvider (live streaming data source)
├── services/
│   ├── __init__.py
│   └── layout_manager.py       ← LayoutManager (panel visibility + persistence)
└── use_cases/
    ├── __init__.py
    ├── load_trace.py            ← LoadTraceUseCase
    └── layout_use_cases.py     ← Layout management use cases
```

| Module | Class | Responsibility |
|--------|-------|----------------|
| `use_cases/load_trace.py` | `LoadTraceUseCase` | Coordinates `tokenize_trace_file` + `build_trace_data` |
| `services/layout_manager.py` | `LayoutManager` | Panel visibility, geometry, persistence via `LayoutStoreAdapter` |
| `providers/trace_provider.py` | `TraceProvider` | Post-process mode: provides `TraceData` to presentation layer |
| `providers/live_provider.py` | `LiveProvider` | Live mode: provides incremental `TraceData` batches |

---

## 3.7 core/infrastructure/ — Infrastructure Layer

**Rule:** All I/O, threading, and external tool integration.

```
core/infrastructure/
├── __init__.py
├── storage/
│   ├── __init__.py
│   └── layout_store_adapter.py ← JSON layout persistence
├── symbol_resolver/
│   ├── __init__.py
│   └── pyelf_adapter.py        ← ELF file parsing via pyelftools
├── streaming/
│   ├── __init__.py
│   └── ctf_stream_listener.py  ← Live babeltrace2 polling
└── workers/
    ├── __init__.py
    ├── load_worker.py           ← Background QThread for trace loading
    ├── symbol_resolver_worker.py ← Async batch addr2line calls
    └── thread_state_worker.py   ← Background state machine processing
```

| Module | Class | Responsibility |
|--------|-------|----------------|
| `workers/load_worker.py` | `LoadWorker` | Runs `LoadTraceUseCase` on a background `QThread`; emits `finished` signal |
| `workers/symbol_resolver_worker.py` | `SymbolResolverWorker` | Batch `addr2line` calls on background `QThread`; emits `finished(dict)` + `progress(int)` |
| `workers/thread_state_worker.py` | `ThreadStateWorker` | Runs `ThreadStateMachine` on background `QThread` |
| `streaming/ctf_stream_listener.py` | `CtfStreamListener` | Polls babeltrace2 output; dispatches events to `LiveProvider` |
| `storage/layout_store_adapter.py` | `LayoutStoreAdapter` | Saves/loads `WorkspaceState` as JSON to `~/.config/ztracer/` |
| `symbol_resolver/pyelf_adapter.py` | `PyElfAdapter` | Wraps `pyelftools` for ELF section parsing |

---

## 3.8 core/presentation/ — Presentation Layer

**Rule:** PySide6 UI only. Imports domain models but not infrastructure (one documented
exception: `heap_profiler.py` imports `SymbolResolverWorker`).

```
core/presentation/
├── __init__.py
├── themes/
│   ├── __init__.py
│   └── dark_theme.py           ← All visual constants, colors, QSS stylesheets
├── viewmodels/
│   ├── __init__.py
│   ├── timeline_viewmodel.py   ← Shared viewport SSoT
│   └── thread_state_viewmodel.py ← Thread lane slots, LOD threshold
└── screens/
    ├── __init__.py
    ├── main_window.py          ← MainWindow (mode-aware, toolbar)
    └── components/
        ├── __init__.py
        ├── timeline_canvas.py  ← CPU Timeline (multi-section)
        ├── thread_state_canvas.py ← Thread State lanes (OpenGL)
        ├── memory_dashboard.py ← 4-quadrant Memory Dashboard
        ├── heap_profiler.py    ← 3-tab Heap Profiler + flamegraph
        ├── thread_legend.py    ← Thread color legend
        ├── details_panel.py    ← Selection details panel
        └── events_grid.py      ← Tabular event log
```

### themes/dark_theme.py

**Purpose:** Single source of truth for all visual constants. No hard-coded values anywhere
else in the presentation layer.

| Constant | Value | Description |
|----------|-------|-------------|
| `NUM_CPUS` | `3` | Number of CPU cores (update for different SMP configs) |
| `CPU_COLORS` | `['#58a6ff', '#3fb950', '#e3b341', '#f85149']` | Per-core colors (blue, green, yellow, red) |
| `BG_DARK` | `'#1e222b'` | Main canvas background |
| `BG_PANEL` | `'#16181d'` | Side docks and panels |
| `GOLD` | `'#e3b341'` | Accent / highlight / selected |
| `GREEN_OK` | `'#3fb950'` | Success / loaded state |
| `RED_ERR` | `'#f85149'` | Error / flag markers |
| `ZOOM_IN_FACTOR` | `2.0` | Zoom in multiplier |
| `ZOOM_OUT_FACTOR` | `0.5` | Zoom out multiplier |
| `MIN_RANGE_S` | `1e-4` | Minimum visible time range (100 µs) |

### viewmodels/timeline_viewmodel.py

**Purpose:** Single Source of Truth for the shared viewport state. All `_SectionView`
instances connect to `viewport_changed` and update together.

| Signal | Payload | Description |
|--------|---------|-------------|
| `viewport_changed` | `(t_start, t_end)` | Emitted on every zoom or pan |
| `segment_selected` | `Optional[Segment]` | Emitted when user clicks a segment |
| `selection_changed` | `(t0, t1)` | Emitted when range selection completes |

| Property | Type | Description |
|----------|------|-------------|
| `t_start` | `float` | Left edge of visible viewport (seconds) |
| `t_end` | `float` | Right edge of visible viewport (seconds) |
| `sel_start` | `Optional[float]` | First click of range selection |
| `sel_end` | `Optional[float]` | Second click of range selection |
| `flag_mode_active` | `bool` | When True, mouse clicks place flags instead of selecting |
| `follow_live` | `bool` | When True (live mode), viewport auto-scrolls to latest events |

### viewmodels/thread_state_viewmodel.py

| Constant | Value | Description |
|----------|-------|-------------|
| `MAX_SLOTS` | `10` | Maximum simultaneously visible thread state lanes |
| `LOD_THRESHOLD_S` | `0.100` | 100 ms — Detail Mode threshold |

---

## 3.9 core/tests/ — Test Suite

```
core/tests/
├── __init__.py
├── domain/
│   ├── __init__.py
│   ├── test_parsers.py         ← 29 tests: tokenizer, strategies, viewport query
│   ├── test_analytics.py       ← 15 tests: ExecutionProfiler, HeapReplayer
│   └── test_thread_state.py    ← 24 tests: state machine, segment invariants
└── application/
    ├── __init__.py
    └── test_layout_manager.py  ← 17 tests: LayoutManager, LayoutStoreAdapter
```

**Total: 85 tests. All must pass before any PR.**

| Test File | Tests | Coverage |
|-----------|-------|----------|
| `test_parsers.py` | 29 | Timestamp parsing, tokenizer, all 6 strategies, CPU 2 lane, viewport query, layout state |
| `test_analytics.py` | 15 | `ExecutionProfiler.hot_functions`, `HeapReplayer.build_timeline`, edge cases |
| `test_thread_state.py` | 24 | State machine rules, `StateSegment` invariants, blocking event handling |
| `test_layout_manager.py` | 17 | `LayoutManager` CRUD, `LayoutStoreAdapter` round-trip, JSON persistence |

### Running Tests

```bash
cd zTracer/ztracer_visualizer

# Run all test suites
python core/tests/domain/test_parsers.py -v
python core/tests/domain/test_analytics.py -v
python core/tests/domain/test_thread_state.py -v
python core/tests/application/test_layout_manager.py -v
```

---

## 3.10 dummy_apps/ — Demo Applications

```
dummy_apps/
├── CMakeLists.txt              ← Top-level CMake for all dummy apps
├── dummy_apps.c                ← Main application entry point
├── dummy_apps.h                ← Shared application header
├── Kconfig                     ← Kconfig for dummy app selection
├── dummy_audio/                ← Audio pipeline simulation (aud_mixer, aud_decoder)
├── dummy_camera/               ← Camera pipeline simulation (cam_encoder, cam_capture, cam_isp)
├── dummy_display/              ← Display pipeline simulation (disp_render)
├── dummy_network/              ← Network stack simulation (net_rx)
└── dummy_sensor/               ← Sensor pipeline simulation
```

**Purpose:** Provides a realistic multi-threaded workload for testing zTracer. Each
`dummy_*` module creates one or more Zephyr threads that simulate real application behavior
(sleep cycles, memory allocations, CPU-intensive work).

**Thread names in traces:**
- `aud_mixer`, `aud_decoder` — from `dummy_audio/`
- `cam_encoder`, `cam_capture`, `cam_isp` — from `dummy_camera/`
- `disp_render` — from `dummy_display/`
- `net_rx` — from `dummy_network/`

---

## 3.11 Ownership and Modification Guidelines

### 3.11.1 Ownership Matrix

| Component | Primary Owner | Secondary Owner | Review Required |
|-----------|--------------|-----------------|-----------------|
| Firmware probe (`ztracer_probe/`) | Firmware team | — | Yes |
| CTF patch (`zephyr_patches/`) | Firmware team | — | Yes |
| Domain layer (`core/domain/`) | Visualizer team | — | Yes |
| Application layer (`core/application/`) | Visualizer team | — | Yes |
| Infrastructure layer (`core/infrastructure/`) | Visualizer team | — | Yes |
| Presentation layer (`core/presentation/`) | Visualizer team | — | Yes |
| Test suite (`core/tests/`) | Visualizer team | — | Yes |
| Demo apps (`dummy_apps/`) | Visualizer team | Firmware team | No |
| Zephyr source (`zephyr/`) | Zephyr project | — | ❌ Do not modify |

### 3.11.2 Safe Modification Patterns

| Change | Files to Modify | Tests to Run |
|--------|----------------|--------------|
| Add a new CPU core | `dark_theme.py` (NUM_CPUS), `strategies.py` (NUM_CPUS) | All 85 tests |
| Add a new probe event | `line_tokenizer.py`, `trace.py` (accessor), `memory_dashboard.py` or relevant widget | `test_parsers.py` |
| Add a new blocking event | `thread_state.py` (BLOCKING_EVENTS) | `test_thread_state.py` |
| Add a new thread state lane | `thread_state_viewmodel.py` (MAX_SLOTS), `thread_state_canvas.py` | `test_thread_state.py` |
| Change thread colors | `trace.py` (`thread_color()`) only | `test_parsers.py` |
| Add a new timeline section | `timeline_canvas.py` (new `_TimelineSection` subclass) | Manual UI test |
| Add a new memory metric | `trace.py` (property), `memory_dashboard.py` (`_refresh_*`) | `test_analytics.py` |
| Change sampling period | `prj.conf` (`CONFIG_ZTRACER_PROBE_MOD_PERIOD_MS`) | Firmware rebuild |

### 3.11.3 Files That Must Never Be Modified

| File | Reason |
|------|--------|
| `zephyr/` (entire tree) | West-managed; changes lost on `west update` |
| `zephyr-sdk-0.17.4/` | SDK installation; changes break builds |
| `ztracer_thread_states_venv/` | Python venv; use `pip install` instead |
| `post_process/qt_viewer/` | Legacy reference; superseded by new architecture |

### 3.11.4 Import Rules (Enforced by Architecture)

```
Domain     → imports nothing from Application, Infrastructure, or Presentation
Application → imports from Domain only
Infrastructure → imports from Domain and Application
Presentation → imports from Domain and Application (not Infrastructure, with one exception)

Exception: heap_profiler.py imports SymbolResolverWorker from Infrastructure.
           This is documented and intentional.
```

Violating these rules breaks the clean architecture and makes the domain layer untestable
without a UI environment.