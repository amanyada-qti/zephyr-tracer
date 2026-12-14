<!-- SPDX-License-Identifier: Apache-2.0 -->

# 2. zTracer Technical Overview

---

## Table of Contents

1. [System Architecture](#21-system-architecture)
2. [Firmware Probe Architecture](#22-firmware-probe-architecture)
3. [CTF Trace Pipeline](#23-ctf-trace-pipeline)
4. [Visualizer Architecture](#24-visualizer-architecture)
5. [Clean Architecture Layers](#25-clean-architecture-layers)
6. [Data Flow — End to End](#26-data-flow--end-to-end)
7. [Operating Modes](#27-operating-modes)
8. [Key Design Decisions](#28-key-design-decisions)

---

## 2.1 System Architecture

zTracer consists of two independent subsystems that communicate through a standard file
format (CTF binary stream / babeltrace2 text):

```mermaid
graph TB
    subgraph Target["Target: QEMU Cortex-A53 SMP"]
        APP["Application Threads\n(cam_encoder, aud_mixer, net_rx, ...)"]
        KERNEL["Zephyr Kernel\n(scheduler, heap, slabs, MMU)"]
        PROBE["zTracer Probe\n(background service)"]
        CTF_SUBSYS["Zephyr CTF Subsystem\n(kernel tracing hooks)"]

        APP -->|"k_malloc, k_sleep, mutex"| KERNEL
        KERNEL -->|"thread_switched_in/out\nisr_enter/exit"| CTF_SUBSYS
        PROBE -->|"perf_* named events\nevery 1s + on context switch"| CTF_SUBSYS
        CTF_SUBSYS -->|"CTF binary stream"| UART["UART / PTY\n/dev/pts/XX"]
    end

    subgraph Host["Host: Linux Workstation"]
        CAPTURE["stty + cat\n(raw PTY capture)"]
        CTF_DIR["ctf/ directory\n(channel0_0 + metadata)"]
        BT2["babeltrace2\n(CTF decoder)"]
        TRACE_TXT["trace.txt\n(human-readable events)"]

        subgraph VIZ["zTracer Visualizer (Python/PySide6)"]
            TOKENIZER["LineTokenizer\n(line_tokenizer.py)"]
            STRATEGIES["build_trace_data()\n(strategies.py)"]
            TRACE_DATA["TraceData\n(domain model)"]
            DASHBOARDS["CPU Dashboard\nMemory Dashboard\nHeap Profiler"]
        end

        UART -->|"raw bytes"| CAPTURE
        CAPTURE --> CTF_DIR
        CTF_DIR -->|"babeltrace2 ctf/"| BT2
        BT2 --> TRACE_TXT
        TRACE_TXT -->|"tokenize_trace_file()"| TOKENIZER
        TOKENIZER -->|"events dict"| STRATEGIES
        STRATEGIES -->|"Segment list"| TRACE_DATA
        TRACE_DATA --> DASHBOARDS
    end
```

---

## 2.2 Firmware Probe Architecture

The firmware probe (`ztracer_probe/`) is a Zephyr background service thread that runs
at the lowest priority. It never preempts application threads.

```mermaid
graph LR
    subgraph Probe["zTracer Probe (C background service)"]
        TIMER["Periodic Timer\n(CONFIG_ZTRACER_PROBE_MOD_PERIOD_MS = 1000ms)"]
        SCHED_HOOK["Scheduler Hook\n(thread_switched_in/out)"]

        subgraph PERIODIC["Periodic Sampling (every 1s)"]
            CPU_LOAD["CPU Load\nperf_cpu_load"]
            THREAD_INFO["Thread Info\nperf_tid_map\nperf_thread_prio\nperf_thread_cpu\nperf_thread_util\nperf_thread_exec"]
            STACK["Stack HWM\nperf_thread_stack\nperf_stack_alloc"]
            HEAP["Heap Stats\nperf_heap_alloc\nperf_heap_free\nperf_heap_max"]
            SLAB["Slab Stats\nperf_slab_used\nperf_slab_free\nperf_slab_max"]
            MEM["Memory Stats\nperf_phys_ram\nperf_rom_*\nperf_mmu_status\nperf_guard_band\nperf_vas_pas\nperf_page_*"]
            CALLSTACK["Call-Stack Samples\nperf_cs_thread"]
        end

        subgraph PUSH["Push Events (on every context switch / function call)"]
            SWITCH["thread_switched_in\nthread_switched_out\n(cpu_id, thread_id, prio)"]
            MIGRATION["perf_migration\n(thread moved between cores)"]
            HEAP_ALLOC["perf_heap_tid_alloc\nperf_heap_tid_free\n(per-allocation)"]
            FN_TRACE["perf_fn_enter\nperf_fn_exit\n(per function call/return)\n[CONFIG_ZTRACER_FN_TRACE_APP/ALL]"]
        end

        TIMER --> PERIODIC
        SCHED_HOOK --> PUSH
    end

    CTF["Zephyr CTF Subsystem\n(named_event + native events)"]
    PERIODIC --> CTF
    PUSH --> CTF
```

### 2.2.1 Event Categories

| Category | Emission Trigger | Event Names | Purpose |
|----------|-----------------|-------------|---------|
| **Context Switch** | Every scheduler preemption | `thread_switched_in`, `thread_switched_out` | CPU lane segments |
| **ISR** | Every interrupt entry/exit | `isr_enter`, `isr_exit` | Interrupt activity |
| **Thread Lifecycle** | Thread create/abort/suspend | `thread_sched_ready`, `thread_create`, `thread_abort` | State machine |
| **Periodic Probe** | Every `PERIOD_MS` (default 1s) | `perf_cpu_load`, `perf_tid_map`, `perf_thread_*` | Load, utilization |
| **Memory Probe** | Every `PERIOD_MS` | `perf_heap_*`, `perf_heap_pool`, `perf_slab_*`, `perf_slab_info`, `perf_phys_ram`, `perf_rom_*` | Memory metrics |
| **System Probe** | Every `PERIOD_MS` | `perf_mmu_status`, `perf_guard_band`, `perf_vas_pas`, `perf_page_*` | System config |
| **Heap Allocation** | Every `k_malloc` / `k_free` | `perf_heap_tid_alloc`, `perf_heap_tid_free` | Per-thread heap |
| **Call Stack** | Every `PERIOD_MS` | `perf_cs_thread` | CPU flamegraph |
| **Function Tracing** | Every function call/return (instrumented files only) | `perf_fn_enter`, `perf_fn_exit` | Call timeline tooltip |

### 2.2.2 CTF Patch

The standard Zephyr CTF subsystem does not include `cpu_id` or `priority` in
`thread_switched_in/out` events. zTracer applies a small patch:

```bash
git -C $ZEPHYR_BASE apply zTracer/zephyr_patches/ztracer_ctf_changes.patch
```

**What the patch adds:**
- `cpu_id` field to `thread_switched_in` and `thread_switched_out` events.
- `prio` field to `thread_switched_in` and `thread_switched_out` events.

Without this patch, the visualizer falls back to Strategy 3 (polling-based segment
building), which has lower temporal resolution.

---

## 2.3 CTF Trace Pipeline

```mermaid
sequenceDiagram
    participant QEMU as QEMU (Cortex-A53)
    participant PTY as /dev/pts/XX (PTY)
    participant CAT as cat (raw capture)
    participant CTF as ctf/ directory
    participant BT2 as babeltrace2
    participant TXT as trace.txt
    participant VIZ as zTracer Visualizer

    QEMU->>PTY: CTF binary stream (UART)
    Note over QEMU,PTY: stty -F /dev/pts/XX raw -echo
    PTY->>CAT: raw bytes
    CAT->>CTF: channel0_0 binary file
    Note over CTF: metadata file copied from<br/>$ZEPHYR_BASE/subsys/tracing/ctf/tsdl/
    CTF->>BT2: babeltrace2 ctf/
    BT2->>TXT: Human-readable event log
    Note over TXT: [HH:MM:SS.nnnnnnnnn] event: { field = value, ... }
    TXT->>VIZ: tokenize_trace_file(path)
    VIZ->>VIZ: build_trace_data(path, events)
    VIZ->>VIZ: Render dashboards
```

### 2.3.1 Trace File Format

babeltrace2 decodes the CTF binary stream into a human-readable text format:

```
[05:30:03.837708832] (+0.000035312) thread_switched_out: { cpu_id = 0, thread_id = 1073936880, prio = 15, name = "idle 00" }
[05:30:03.837900560] (+0.000191728) thread_switched_in:  { cpu_id = 0, thread_id = 1073930048, prio = 5,  name = "aud_mixer" }
[05:30:03.838098096] (+0.000197536) named_event: { name = "perf_cpu_load", arg0 = 0, arg1 = 75 }
[05:30:03.838168976] (+0.000070880) named_event: { name = "perf_tid_map",  arg0 = 5, arg1 = 1073930048 }
```

**Timestamp format:** `HH:MM:SS.nnnnnnnnn` (absolute wall-clock time from trace start).
All timestamps are normalized to **relative seconds** from the first event during parsing.

---

## 2.4 Visualizer Architecture

The visualizer follows a strict **Clean Architecture** pattern with four layers. No layer
may import from a layer above it.

```mermaid
graph TB
    subgraph PRESENTATION["Presentation Layer (PySide6 UI)"]
        MW["MainWindow"]
        TC["TimelineCanvas"]
        TSC["ThreadStateCanvas"]
        MD["MemoryDashboard"]
        HP["HeapProfilerWindow"]
        TL["ThreadLegend"]
        DP["DetailsPanel"]
        EG["EventsGrid"]
        TVM["TimelineViewModel"]
        TSVM["ThreadStateViewModel"]
        DT["dark_theme.py"]
    end

    subgraph APPLICATION["Application Layer (Orchestration)"]
        LTU["LoadTraceUseCase"]
        LM["LayoutManager"]
        TP["TraceProvider"]
        LP["LiveProvider"]
    end

    subgraph INFRASTRUCTURE["Infrastructure Layer (I/O)"]
        LW["LoadWorker (QThread)"]
        SRW["SymbolResolverWorker (QThread)"]
        TSW["ThreadStateWorker (QThread)"]
        CSL["CtfStreamListener (live polling)"]
        LSA["LayoutStoreAdapter (JSON)"]
        PE["PyElfAdapter"]
    end

    subgraph DOMAIN["Domain Layer (Pure Python)"]
        TD["TraceData"]
        SEG["Segment"]
        SS["StateSegment"]
        TC2["thread_color()"]
        LT["LineTokenizer"]
        ST["strategies.py\nbuild_trace_data()"]
        TSM["ThreadStateMachine"]
        EP["ExecutionProfiler"]
        HR["HeapReplayer"]
    end

    PRESENTATION -->|"imports models only"| DOMAIN
    APPLICATION -->|"orchestrates"| DOMAIN
    APPLICATION -->|"uses"| INFRASTRUCTURE
    INFRASTRUCTURE -->|"reads/writes"| DOMAIN
    PRESENTATION -->|"calls use cases"| APPLICATION

    style DOMAIN fill:#1a3a1a,color:#3fb950
    style APPLICATION fill:#1a2a3a,color:#58a6ff
    style INFRASTRUCTURE fill:#2a1a3a,color:#bc8cff
    style PRESENTATION fill:#3a2a1a,color:#e3b341
```

---

## 2.5 Clean Architecture Layers

### 2.5.1 Domain Layer

**Location:** `core/domain/`
**Rule:** Pure Python. No PySide6, no subprocess, no file I/O, no infrastructure imports.

| Module | Responsibility |
|--------|----------------|
| `models/trace.py` | `TraceData`, `Segment`, `thread_color()` — canonical data model |
| `models/thread_state.py` | `STATE_*` constants, `StateSegment`, `Transition`, `BLOCKING_EVENTS` |
| `models/layout_state.py` | `WorkspaceState`, `PanelConfig` — UI layout persistence model |
| `parsers/line_tokenizer.py` | CTF text → structured `events` dict |
| `parsers/strategies.py` | `build_trace_data()` — 6 segment-building strategies |
| `parsers/thread_state_machine.py` | CTF events → `StateSegment` timelines |
| `analytics/execution_profiler.py` | `hot_functions()`, `thread_callstack_samples()` |
| `analytics/heap_replayer.py` | Per-thread outstanding heap bytes timeline |

### 2.5.2 Application Layer

**Location:** `core/application/`
**Rule:** Orchestrates domain objects. No UI imports.

| Module | Responsibility |
|--------|----------------|
| `use_cases/load_trace.py` | `LoadTraceUseCase` — coordinates tokenizer + strategy selection |
| `services/layout_manager.py` | `LayoutManager` — panel visibility, geometry, persistence |
| `providers/analyzer_provider.py` | `AnalyzerProvider` — post-process mode data source |
| `providers/live_provider.py` | `LiveProvider` — live streaming mode data source |

### 2.5.3 Infrastructure Layer

**Location:** `core/infrastructure/`
**Rule:** All I/O, threading, and external tool integration lives here.

| Module | Responsibility |
|--------|----------------|
| `workers/load_worker.py` | `LoadWorker` — background `QThread` for trace file loading |
| `workers/symbol_resolver_worker.py` | `SymbolResolverWorker` — async batch `addr2line` calls |
| `workers/thread_state_worker.py` | `ThreadStateWorker` — background state machine processing |
| `streaming/ctf_stream_listener.py` | `CtfStreamListener` — live babeltrace2 polling |
| `storage/layout_store_adapter.py` | `LayoutStoreAdapter` — JSON layout persistence |
| `symbol_resolver/pyelf_adapter.py` | `PyElfAdapter` — ELF file parsing via `pyelftools` |
| `ctf_decoder.py` | In-process pure-Python CTF decoder (TSDL metadata + binary stream), babeltrace2-compatible fallback |

### 2.5.4 Presentation Layer

**Location:** `core/presentation/`
**Rule:** PySide6 UI only. Imports domain models but not infrastructure (with one documented
exception: `heap_profiler.py` imports `SymbolResolverWorker`).

| Module | Responsibility |
|--------|----------------|
| `screens/main_window.py` | `MainWindow` — top-level window, mode-aware toolbar |
| `screens/components/timeline_canvas.py` | CPU Timeline (multi-section, range selection) |
| `screens/components/thread_state_canvas.py` | Thread State lanes (OpenGL, LOD) |
| `screens/components/memory_dashboard.py` | 4-quadrant Memory Dashboard |
| `screens/components/heap_profiler.py` | 4-tab Heap Profiler (Allocations, Flamegraph, Call-Chain Ledger, CPU Profiling) |
| `screens/components/thread_legend.py` | Thread color legend |
| `screens/components/details_panel.py` | Selection details panel |
| `screens/components/events_grid.py` | Tabular event log |
| `viewmodels/timeline_viewmodel.py` | Shared viewport SSoT (Single Source of Truth) |
| `viewmodels/thread_state_viewmodel.py` | Thread lane slots, LOD threshold |
| `themes/dark_theme.py` | All visual constants, colors, formatters |

---

## 2.6 Data Flow — End to End

```mermaid
flowchart TD
    A["trace.txt\n(babeltrace2 text)"] --> B

    subgraph PARSE["Parsing Pipeline"]
        B["tokenize_trace_file(path)\nline_tokenizer.py"]
        C["events dict\n{event_name: [(ts, arg0, arg1), ...]}"]
        D["build_trace_data(path, events)\nstrategies.py"]
        E["TraceData\n(segments, cpu_segments, thread_name_map,\ntotal_duration, events)"]
        B --> C --> D --> E
    end

    subgraph STATE["State Machine Pipeline"]
        F["ThreadStateMachine\nthread_state_machine.py"]
        G["StateSegment timelines\n{tid: [StateSegment, ...]}"]
        F --> G
    end

    A --> F

    subgraph ANALYTICS["Analytics Pipeline"]
        H["ExecutionProfiler\nexecution_profiler.py"]
        I["HeapReplayer\nheap_replayer.py"]
    end

    E --> H
    E --> I

    subgraph VM["ViewModels"]
        J["TimelineViewModel\n(viewport, selection, segments)"]
        K["ThreadStateViewModel\n(active_slots, LOD)"]
    end

    E --> J
    G --> K

    subgraph UI["Presentation Layer"]
        L["TimelineCanvas\n(CPU Cores, Load, Range)"]
        M["ThreadStateCanvas\n(RUNNING/READY/BLOCKED)"]
        N["MemoryDashboard\n(Stack, Heap, Slab, RAM)"]
        O["HeapProfilerWindow\n(Alloc Table, Flamegraph, CPU)"]
    end

    J --> L
    K --> M
    E --> N
    E --> O
    H --> O
    I --> N
```

### 2.6.1 Segment-Building Strategy Selection

`build_trace_data()` selects one of six strategies based on available event types:

```mermaid
flowchart TD
    A["events dict"] --> B{native_in AND\nnative_out?}
    B -->|No| C{thread_cpu\nevents?}
    C -->|Yes| S3["Strategy 3\nPolling fallback\n(perf_thread_cpu)"]
    C -->|No| S6["Strategy 6\nEmpty result"]

    B -->|Yes| D{perf_tid_map\nevents?}
    D -->|Yes| E{native_has_cpu?}
    E -->|Yes| S1["Strategy 1 ✅ Best\nNative + TID map + CPU ID\nTrue per-core lanes"]
    E -->|No| S4["Strategy 4\nNative + TID map\nNo CPU ID"]

    D -->|No| F{native_has_cpu?}
    F -->|Yes| S2["Strategy 2\nNative + CPU ID\nNo probe TID map"]
    F -->|No| S5["Strategy 5\nNative only\nNo CPU ID, no probe"]

    style S1 fill:#1a3a1a,color:#3fb950
```

---

## 2.7 Operating Modes

zTracer supports two operating modes that share the same core architecture:

### 2.7.1 Post-Process Mode

```mermaid
sequenceDiagram
    participant USER as Engineer
    participant CLI as Command Line
    participant LW as LoadWorker (QThread)
    participant TD as TraceData
    participant UI as Dashboards

    USER->>CLI: python post_process/main.py trace.txt
    CLI->>LW: LoadTraceUseCase.execute(path)
    LW->>LW: tokenize_trace_file(path)
    LW->>LW: build_trace_data(path, events)
    LW->>TD: TraceData (complete)
    LW->>UI: trace_loaded signal
    UI->>UI: Render all dashboards
    USER->>UI: Zoom, pan, click, select
```

**Characteristics:**
- Full trace loaded into memory at startup.
- All dashboards available simultaneously.
- Range selection, flamegraph, and symbol resolution all available.
- No time limit on trace duration.

### 2.7.2 Live Streaming Mode

```mermaid
sequenceDiagram
    participant QEMU as QEMU (running)
    participant CSL as CtfStreamListener
    participant LP as LiveProvider
    participant TD as TraceData (incremental)
    participant UI as Dashboards

    QEMU->>CSL: CTF binary stream (channel0_0 + metadata)
    loop Every interval (default 2s)
        CSL->>CSL: Poll — pure-Python decode (ctf_decoder),
        CSL->>CSL: falls back to babeltrace2 subprocess on failure
        CSL->>LP: new_events batch
        LP->>TD: Merge into TraceData
        LP->>UI: trace_initialized / incremental_update signal
        UI->>UI: Re-render with new data
    end
    Note over UI: "Follow Live" mode: viewport auto-scrolls to latest events
    Note over UI: "Pause/Inspect" mode: viewport frozen for analysis
```

**Characteristics:**
- Trace data arrives in batches every `--interval` seconds (default 2s, minimum 0.5s).
- Decoding uses the same in-process, pure-Python `ctf_decoder` as post-process
  mode — no `babeltrace2` dependency in the common case.  `babeltrace2` is
  used only as an automatic fallback if the pure-Python decode fails once.
- CPU Timeline, CPU Load, Memory Dashboard (all 4 quadrants + System
  Overview), Thread Legend, and Selection Details all refresh on every tick.
- `EventsGrid`, `RangeSelectionSection`, the **Thread State Timeline**
  (per-thread RUNNING/READY/BLOCKED lanes and its hover tooltips), and the
  **Heap Profiler** window are all omitted — see §2.7.3.
- "Follow Live" button: viewport auto-scrolls to the latest events.
- "Pause/Inspect" button: freezes the viewport for detailed analysis.

### 2.7.3 Mode Comparison

| Aspect | Post-Process Mode | Live Streaming Mode |
|--------|------------------|---------------------|
| **Data source** | `ztrace/` folder, `ctf/` folder, or `trace.txt` | `ctf/` folder (CTF capture directory) |
| **Decoder** | Pure-Python `ctf_decoder` (babeltrace2-compatible fallback for legacy `trace.txt`) | Pure-Python `ctf_decoder`, falls back to `babeltrace2` subprocess |
| **Entry point** | `post_process/main.py` | `live/main.py` |
| **Trace completeness** | Full trace at load time | Incremental batches |
| **EventsGrid** | ✅ Available | ❌ Disabled (performance) |
| **Range Selection** | ✅ Available | ❌ Disabled |
| **Thread State Timeline** | ✅ Available (lanes + tooltips) | ❌ Disabled |
| **Heap Profiler** | ✅ Available (all 4 tabs) | ❌ Disabled |
| **Thread Legend / Selection Details** | ✅ Available | ✅ Available, refreshes every tick |
| **Symbol resolution** | ✅ Full (Heap Profiler only) | ❌ N/A (Heap Profiler disabled) |
| **Viewport behavior** | Manual zoom/pan | Follow Live or Pause |

---

## 2.8 Key Design Decisions

### 2.8.1 Why CTF (Common Trace Format)?

CTF is the native tracing format of the Zephyr kernel. It is:
- **Binary and compact** — minimal overhead on the target.
- **Self-describing** — the `metadata` file describes all event types.
- **Standardized** — decoded by the open-source `babeltrace2` tool.
- **Extensible** — the `named_event` type allows the probe to emit arbitrary key-value pairs
  without modifying the CTF metadata schema.

### 2.8.2 Why a Pure-Python CTF Decoder (with babeltrace2 as Fallback)?

Both Post-Process and Live modes decode CTF binary streams in-process via
`core.infrastructure.ctf_decoder` — a minimal TSDL metadata parser plus a
binary event-record decoder, verified 0-diff against `babeltrace2` output.
This means:
- No `babeltrace2` installation is required in the common case, on either
  platform.
- Live mode can safely re-decode a growing `channel0_0` file on every poll
  tick — the decoder stops cleanly at the first incomplete trailing record.

**Fallback:** if the pure-Python decode fails once (e.g. an unsupported
multi-stream CTF layout), the listener falls back to the `babeltrace2`
subprocess for the rest of the session. `babeltrace2`-decoded `trace.txt`
files are also still accepted directly in Post-Process mode for legacy/
scripted use.

### 2.8.3 Why Clean Architecture?

The clean architecture separation ensures:
- **Testability:** Domain logic (parsing, analytics) is tested without any UI or I/O.
- **Dual-mode support:** The same domain layer serves both post-process and live modes.
- **Maintainability:** UI changes do not affect parsing logic and vice versa.
- **170 unit tests** cover the domain and application layers with zero UI dependencies.

### 2.8.4 Why Golden-Angle Thread Colors?

```python
hue = (float(thread_idx) * 137.508) % 360.0
```

The golden angle (137.508°) is the most irrational rotation in the unit circle — it
maximizes the minimum angular distance between any two consecutive hues. This guarantees
that the first 50 thread colors are all visually distinct, even when many threads are
active simultaneously.

### 2.8.5 Why QOpenGLWidget for Thread State Lanes?

The Thread State Timeline can render thousands of tiny state blocks (RUNNING/READY/BLOCKED)
per thread per second. Using `QOpenGLWidget` with GPU-accelerated rendering allows the
canvas to handle dense timelines at microsecond zoom levels without frame drops.

### 2.8.6 Why Async Tracing Mode for Function Tracing?

`CONFIG_TRACING_ASYNC=y` is required when `-finstrument-functions` is enabled
(`CONFIG_ZTRACER_FN_TRACE_APP/ALL=y`). With synchronous tracing (`CONFIG_TRACING_SYNC=y`),
every `perf_fn_enter/exit` event would block the calling thread on a UART write — one
blocking write per function call and return. This would:

1. Severely distort the timing measurements (the whole point of function tracing).
2. Cause priority inversion — high-priority threads blocked on UART writes.

With async mode, events are queued in a 4096-byte ring buffer and drained by a background
thread. The calling thread is never blocked.

**Cross-window ELF sync:** The Heap Profiler and the CPU Dashboard use separate resolver
instances. When the user loads an ELF in the Heap Profiler and clicks "Resolve Symbols",
`HeapProfilerPanel` emits `elf_resolved = Signal(str)`. `MainWindow` connects this signal
to `_on_heap_elf_resolved()`, which updates the shared `ElfSymbolResolver` and propagates
it to the Thread State Canvas. This ensures function names are resolved in the call timeline
tooltip without requiring a separate `File → Set ELF path…` step.

### 2.8.7 Why Binary Search for Viewport Queries?

`TraceData.segments` is sorted by `start_time` at parse time. The viewport query:

```python
def query_segments_in_range(self, t_start: float, t_end: float) -> List[Segment]:
```

uses `bisect` for O(log N + K) complexity instead of O(N) linear scan. For a 36-second
trace with 13,000+ segments, this reduces viewport query time from ~1ms to ~10µs.