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
├── docs/                       ← Project documentation
├── README.md                   ← Project README
├── CONTRIBUTING.md             ← Contribution guidelines
├── CODE-OF-CONDUCT.md          ← Code of conduct
└── SECURITY.md                 ← Security policy
```

---

## 3.2 zTracer/ — Firmware and Visualizer Root

```
zTracer/
├── main.c                      ← Firmware entry point
├── prj.conf                    ← Active Kconfig configuration
├── Kconfig                     ← Kconfig option definitions
├── CMakeLists.txt              ← Zephyr CMake build file
├── README.md                   ← zTracer README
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

### prj.conf — Active Kconfig Options

```kconfig
# Zephyr tracing subsystem
CONFIG_TRACING=y
CONFIG_TRACING_CTF=y

# zTracer probe
CONFIG_ZTRACER_PROBE_MOD_ENABLED=y
CONFIG_ZTRACER_PROBE_MOD_INTERVAL_MS=1000   # Sampling period (ms)

# SMP configuration
CONFIG_MP_MAX_NUM_CPUS=2                  # Number of CPU cores

# Memory features
CONFIG_HEAP_MEM_POOL_SIZE=32768
CONFIG_THREAD_MONITOR=y
CONFIG_FRAME_POINTER=y                    # Heap profiler + call-stack sampling
```

---

## 3.3 ztracer_probe/ — Firmware Probe

```
ztracer_probe/
├── Kconfig                     ← Probe-specific Kconfig options
├── CMakeLists.txt              ← Probe CMake build
├── ztracer_probe_mod.c         ← Probe implementation (periodic sampling + heap hooks)
├── ztracer_probe_mod.h         ← Public probe API
└── ztracer_fn_trace.c          ← GCC -finstrument-functions hooks (NEW)
```

| File | Purpose | Ownership |
|------|---------|-----------|
| `ztracer_probe_mod.c` | Background service thread; periodic `perf_*` events + `__wrap_k_malloc/free` heap hooks | Firmware team |
| `ztracer_probe_mod.h` | Public API: `ztracer_probe_mod_init()`, `ztracer_probe_mod_start()`, `ztracer_probe_mod_stop()` | Firmware team |
| `ztracer_fn_trace.c` | `__cyg_profile_func_enter/exit` hooks; emits `perf_fn_enter/exit` CTF events | Firmware team |
| `Kconfig` | `CONFIG_ZTRACER_PROBE_MOD_*` + `ZTRACER_FN_TRACE_SCOPE` option definitions | Firmware team |

### Probe Kconfig Options

| Option | Default | Description |
|--------|---------|-------------|
| `CONFIG_ZTRACER_PROBE_MOD_ENABLED` | `n` | Enable the zTracer probe service |
| `CONFIG_ZTRACER_PROBE_MOD_WARMUP_MS` | `500` | Warmup delay before first sample |
| `CONFIG_ZTRACER_PROBE_MOD_STACK_SIZE` | `2048` | Probe thread stack size |
| `CONFIG_ZTRACER_PROBE_MOD_MONITOR_PRIO` | `10` | Probe monitor thread priority (applies to all `perf_*` events) |
| `CONFIG_ZTRACER_PROBE_MOD_INTERVAL_MS` | `1000` | Probe sampling interval (applies to all polled `perf_*` events) |
| `CONFIG_ZTRACER_FN_TRACE_OFF` | default | Function tracing disabled (Tier 0) |
| `CONFIG_ZTRACER_FN_TRACE_APP` | — | Instrument one source file only (Tier 1) |
| `CONFIG_ZTRACER_FN_TRACE_ALL` | — | Instrument all app code except kernel (Tier 2, QEMU/PTY only) |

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

| Directory | Purpose |
|-----------|---------|
| `live/` | Live streaming mode launcher |
| `post_process/` | Post-process mode launcher |
| `core/` | Shared domain, application, infrastructure, presentation |

### Entry Points

| Entry Point | Command | Mode |
|-------------|---------|------|
| `post_process/main.py` | `python post_process/main.py trace.txt` | Post-process (offline) |
| `post_process/main.py` | `python post_process/main.py --file trace.txt --elf build/zephyr/zephyr.elf` | Post-process with symbols |
| `live/main.py` | `python live/main.py --ctf ctf/ --interval 2.0` | Live streaming |

---

## 3.5 core/domain/ — Domain Layer

**Rule:** Pure Python. No PySide6, no subprocess, no file I/O, no infrastructure imports.
**Test coverage:** 153 unit tests across 6 domain test files (see §3.9).

```
core/domain/
├── __init__.py
├── models/
│   ├── __init__.py
│   ├── trace.py                ← TraceData, Segment, thread_color()
│   ├── thread_state.py         ← STATE_*, StateSegment, Transition, BLOCKING_EVENTS
│   ├── layout_state.py         ← WorkspaceState, PanelConfig, DEFAULT_WORKSPACE_STATE
│   └── symbols.py              ← Frame, AllocRecord (heap profiler data structures)
├── parsers/
│   ├── __init__.py
│   ├── line_tokenizer.py       ← CTF text → events dict
│   ├── strategies.py           ← build_trace_data() — 6 strategies
│   └── thread_state_machine.py ← CTF events → StateSegment timelines
└── analytics/
    ├── __init__.py
    ├── execution_profiler.py   ← hot_functions(), thread_callstack_samples()
    ├── heap_replayer.py        ← Per-thread outstanding heap bytes timeline
    ├── call_chain_ledger.py    ← CallChainLedger, LedgerNode, build_ledger_from_trace()
    └── call_timeline.py        ← FunctionFrame, build_call_timeline(), format_call_tree()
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
| `STATE_BLOCKED` | `int` | `0` | Generic blocked (backward compat / unknown cause) |
| `STATE_READY` | `int` | `1` | Thread runnable but not scheduled |
| `STATE_RUNNING` | `int` | `2` | Thread executing on a CPU core |
| `STATE_SLEEPING` | `int` | `3` | Blocked on a timeout (`k_sleep`) |
| `STATE_PENDING` | `int` | `4` | Blocked on a sync object (semaphore / mutex) |
| `STATE_SUSPENDED` | `int` | `5` | `k_thread_suspend()` called |
| `STATE_DEAD` | `int` | `6` | `k_thread_abort()` / natural exit |
| `BLOCKING_EVENTS` | `frozenset` | `{'mutex_lock_blocking', 'semaphore_take_blocking', 'k_sleep_enter'}` | Events that transition a thread to BLOCKED/PENDING/SLEEPING |
| `StateSegment` | `dataclass` | — | Non-overlapping time interval with state and cause |
| `Transition` | `dataclass` | — | Audit log entry for state machine transitions |

### models/symbols.py

**Purpose:** Data structures for the Heap Profiler.

| Class | Description |
|-------|-------------|
| `Frame` | Single call-stack frame (PC + resolved symbol string). |
| `AllocRecord` | One heap allocation: `seq`, `ts`, `tid`, `tid_name`, `size`, `frames`, `leaked`, `resolved_frames`. |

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
| `_native_tid_to_prio` | `dict` | `{tid_32: prio}` — from native `thread_switched_in/out` `prio` field |
| `_alloc_callstacks` | `dict` | `{seq: {'ts', 'tid', 'size', 'frames'}}` |
| `perf_fn_enter` | `list` | `[(ts, addr_lo32, tid_lo32), ...]` |
| `perf_fn_exit` | `list` | `[(ts, addr_lo32, tid_lo32), ...]` |
| `_thread_heap_peak` | `dict` | `{tid_32: peak_bytes}` |

All other `perf_*` named events are stored generically as `events[name].append((ts, arg0, arg1))`.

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

**Note:** `NUM_CPUS` was removed from `strategies.py`. CPU core count is now auto-detected
at parse time via `_detect_n_cpus()` and stored in `TraceData.n_cpus`. `dark_theme.py`
keeps `NUM_CPUS=2` as a UI default only (before trace load).

### parsers/thread_state_machine.py

**Purpose:** Processes CTF events line-by-line to build per-thread state timelines.

**State transition rules:**

| Event | Rule | New State |
|-------|------|-----------|
| `k_sleep_enter` (or any `BLOCKING_EVENTS`) | Rule 0 | Stored in `pending_blocking_event` register |
| `thread_sched_ready` | Rule 1 | `READY` |
| `thread_switched_in` | Rule 2 | `RUNNING` |
| `thread_switched_out` + pending event | Rule 3a | `BLOCKED` / `SLEEPING` / `PENDING` (per `BLOCKING_EVENT_STATE`) |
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

### analytics/call_chain_ledger.py

**Purpose:** Builds a per-thread call-chain memory ledger from heap allocation records.

| Symbol | Description |
|--------|-------------|
| `LedgerNode` | One call-chain node: `alloc_bytes`, `freed_bytes`, `released_bytes`, `cross_frees` |
| `CallChainLedger` | Aggregates `AllocRecord` objects into a tree of `LedgerNode` per thread |
| `build_ledger_from_trace(trace_data)` | Top-level entry point; returns the ledger root per thread |

### analytics/call_timeline.py

**Purpose:** Host-side stack machine that reconstructs per-thread call trees from flat
`perf_fn_enter/exit` event streams emitted by GCC `-finstrument-functions`.

| Symbol | Description |
|--------|-------------|
| `FunctionFrame` | One function invocation: `addr`, `name`, `enter_ts`, `exit_ts`, `depth`, `parent`, `children` |
| `build_call_timeline(fn_enter, fn_exit, tid, resolver=None)` | Stack machine → `List[FunctionFrame]` root frames |
| `frames_in_range(roots, t_start, t_end)` | Returns frames overlapping `[t_start, t_end]` |
| `find_open_frame_at(roots, ts)` | Returns deepest open frame at timestamp `ts` (for "Blocked inside" tooltip) |
| `ancestor_chain(frame, resolver=None)` | Returns `[root_name, ..., frame_name]` path with lazy symbol resolution |
| `format_call_tree(frames, max_lines=12, resolver=None)` | Formats frames as indented text for tooltip display with lazy symbol resolution |

**Lazy symbol resolution:** Both `format_call_tree()` and `ancestor_chain()` accept an
optional `resolver` parameter. If a frame's stored name is a raw hex address and a
configured resolver is available, the name is resolved at display time (on every hover).
This ensures function names are correct regardless of whether the ELF was loaded before
or after the trace.

---

## 3.6 core/application/ — Application Layer

**Rule:** Orchestrates domain objects. No UI imports.

```
core/application/
├── __init__.py
├── providers/
│   ├── __init__.py
│   ├── base_provider.py        ← BaseProvider (shared provider interface)
│   ├── analyzer_provider.py    ← AnalyzerProvider (post-process data source)
│   └── live_provider.py        ← LiveProvider (live streaming data source)
├── services/
│   ├── __init__.py
│   └── layout_manager.py       ← LayoutManager (panel visibility + persistence)
└── use_cases/
    ├── __init__.py
    ├── load_trace.py            ← LoadTraceUseCase
    ├── load_workspace_layout.py ← LoadWorkspaceLayoutUseCase
    ├── save_workspace_layout.py ← SaveWorkspaceLayoutUseCase
    └── reset_workspace_layout.py ← ResetWorkspaceLayoutUseCase
```

| Module | Class | Responsibility |
|--------|-------|----------------|
| `use_cases/load_trace.py` | `LoadTraceUseCase` | Coordinates `tokenize_trace_file` + `build_trace_data` |
| `services/layout_manager.py` | `LayoutManager` | Panel visibility, geometry, persistence via `LayoutStoreAdapter` |
| `providers/analyzer_provider.py` | `AnalyzerProvider` | Post-process mode: provides `TraceData` to presentation layer |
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
│   ├── thread_state_viewmodel.py ← Thread lane slots, LOD threshold
│   └── layout_viewmodel.py     ← Workspace layout state ViewModel
└── screens/
    ├── __init__.py
    ├── main_window.py          ← MainWindow (mode-aware, toolbar)
    └── components/
        ├── __init__.py
        ├── timeline_canvas.py  ← CPU Timeline (multi-section)
        ├── thread_state_canvas.py ← Thread State lanes (OpenGL)
        ├── memory_dashboard.py ← 4-quadrant Memory Dashboard
        ├── heap_profiler.py    ← 4-tab Heap Profiler (Allocations, Flamegraph, Call-Chain Ledger, CPU Profiling)
        ├── thread_legend.py    ← Thread color legend
        ├── details_panel.py    ← Selection details panel
        └── events_grid.py      ← Tabular event log
```

### themes/dark_theme.py

**Purpose:** Single source of truth for all visual constants. No hard-coded values anywhere
else in the presentation layer.

| Constant | Value | Description |
|----------|-------|-------------|
| `NUM_CPUS` | `2` | UI default only (initial widget sizing before trace load); actual CPU count is auto-detected from the trace via `_detect_n_cpus()` and stored in `TraceData.n_cpus` (see §3.5) |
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
│   ├── test_parsers.py           ← 30 tests: tokenizer, strategies, viewport query, slab block size
│   ├── test_analytics.py         ← 15 tests: ExecutionProfiler, HeapReplayer
│   ├── test_thread_state.py      ← 24 tests: state machine, segment invariants
│   ├── test_call_chain_ledger.py ← 27 tests: CallChainLedger, cross-chain frees, ledger nodes
│   ├── test_live_fixes.py        ← 31 tests: live-mode edge cases
│   └── test_call_timeline.py     ← 26 tests: FunctionFrame, stack machine, query helpers
└── application/
    ├── __init__.py
    └── test_layout_manager.py    ← 17 tests: LayoutManager, LayoutStoreAdapter
```

**Total: 170 tests. All must pass before any PR.**

| Test File | Tests | Coverage |
|-----------|-------|----------|
| `test_parsers.py` | 30 | Timestamp parsing, tokenizer, all 6 strategies, viewport query, layout state, slab block size |
| `test_analytics.py` | 15 | `ExecutionProfiler.hot_functions`, `HeapReplayer.build_timeline`, edge cases |
| `test_thread_state.py` | 24 | State machine rules, `StateSegment` invariants, blocking event handling |
| `test_call_chain_ledger.py` | 27 | `CallChainLedger` build, cross-chain free attribution, `LedgerNode` accounting |
| `test_live_fixes.py` | 31 | Live-mode incremental update edge cases |
| `test_call_timeline.py` | 26 | `FunctionFrame`, `build_call_timeline()`, edge cases, query helpers |
| `test_layout_manager.py` | 17 | `LayoutManager` CRUD, `LayoutStoreAdapter` round-trip, JSON persistence |

### Running Tests

```bash
cd zTracer/ztracer_visualizer

python core/tests/domain/test_parsers.py -v
python core/tests/domain/test_analytics.py -v
python core/tests/domain/test_thread_state.py -v
python core/tests/domain/test_call_chain_ledger.py -v
python core/tests/domain/test_live_fixes.py -v
python core/tests/domain/test_call_timeline.py -v
python core/tests/application/test_layout_manager.py -v
```

---

## 3.10 dummy_apps/ — Demo Applications

```
dummy_apps/
├── CMakeLists.txt              ← Top-level CMake for all dummy apps
├── dummy_apps.c                ← Shared helpers (no main(); each module self-starts via SYS_INIT)
├── dummy_apps.h                ← Shared application header
├── Kconfig                     ← Kconfig for dummy app selection
├── dummy_audio/                ← Audio pipeline simulation
├── dummy_camera/               ← Camera pipeline simulation
├── dummy_display/              ← Display pipeline simulation
├── dummy_network/              ← Network stack simulation
├── dummy_sensor/               ← Sensor pipeline simulation
├── dummy_sync/                 ← Synchronization workload (semaphores, mutexes, timers)
└── dummy_mem_test/             ← Deterministic A/B/C/D heap allocation test (Call-Chain Ledger)
```

**Purpose:** Provides a realistic multi-threaded workload for testing zTracer. Each module
auto-starts via `SYS_INIT` and creates one or more Zephyr threads.

For the full module reference — Kconfig flags, thread names, SYS_INIT priorities, and
scenario selectors — see **[`dummy_apps/README.md`](../dummy_apps/README.md)**.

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
| Add a new CPU core | `dark_theme.py` (NUM_CPUS), `prj.conf` (CONFIG_MP_MAX_NUM_CPUS) | All 170 tests |
| Add a new probe event | `line_tokenizer.py`, `trace.py` (accessor), `memory_dashboard.py` or relevant widget | `test_parsers.py` |
| Add a new blocking event | `thread_state.py` (BLOCKING_EVENTS + BLOCKING_EVENT_STATE) | `test_thread_state.py` |
| Add a new thread state lane | `thread_state_viewmodel.py` (MAX_SLOTS), `thread_state_canvas.py` | `test_thread_state.py` |
| Change thread colors | `trace.py` (`thread_color()`) only | `test_parsers.py` |
| Add a new timeline section | `timeline_canvas.py` (new `_TimelineSection` subclass) | Manual UI test |
| Add a new memory metric | `trace.py` (property), `memory_dashboard.py` (`_refresh_*`) | `test_analytics.py` |
| Change sampling period | `prj.conf` (`CONFIG_ZTRACER_PROBE_MOD_INTERVAL_MS`) | Firmware rebuild |
| Change function-trace target file | `dummy_apps/CMakeLists.txt` (change `_NET_SRC` path and `CONFIG_DUMMY_*_ENABLED` condition) | Firmware rebuild |

### 3.11.3 Files That Must Never Be Modified

| File | Reason |
|------|--------|
| `zephyr/` (entire tree) | West-managed; changes lost on `west update` |
| `zephyr-sdk-0.17.4/` | SDK installation; changes break builds |
| `ztracer_thread_states_venv/` | Python venv; use `pip install` instead |

### 3.11.4 Import Rules (Enforced by Architecture)

```
Domain     → imports nothing from Application, Infrastructure, or Presentation
Application → imports from Domain and Infrastructure (e.g. live_provider.py
              imports CtfStreamListener)
Infrastructure → imports from Domain and Application
Presentation → imports from Domain and Application (not Infrastructure, with one exception)

Exception: heap_profiler.py imports SymbolResolverWorker from Infrastructure.
           This is documented and intentional.
```

Violating these rules breaks the clean architecture and makes the domain layer untestable
without a UI environment.