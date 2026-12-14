<!-- SPDX-License-Identifier: Apache-2.0 -->

# 4a. CPU Dashboard — Technical Overview

---

## Table of Contents

1. [Overview](#1-overview)
2. [Probe-Side Data Collection](#2-probe-side-data-collection)
3. [Component Hierarchy](#3-component-hierarchy)
4. [CPU Core Lanes](#4-cpu-core-lanes)
5. [CPU Load Section](#5-cpu-load-section)
6. [CPU Frequency Section](#6-cpu-frequency-section)
7. [Range Selection](#7-range-selection)
8. [Thread State Timeline](#8-thread-state-timeline)
9. [Side Panels](#9-side-panels)
10. [Event Table](#10-event-table)
11. [Viewport Synchronization](#11-viewport-synchronization)
12. [Performance Optimizations](#12-performance-optimizations)
13. [Configuration Reference](#13-configuration-reference)
14. [Diagnostic Workflows](#14-diagnostic-workflows)
15. [Troubleshooting](#15-troubleshooting)

---

## 1. Overview

The CPU Dashboard is the primary visualization surface of the zTracer System Analyzer.
It renders a multi-section, horizontally-synchronized timeline that shows:

- **CPU Core Lanes** — which thread ran on which core at every moment.
- **CPU Load Curves** — per-core utilization percentage over time.
- **CPU Frequency** — *(Future / Not Implemented)* placeholder section.
- **Range Selection** — two-click selection with a statistical summary panel.
- **Thread State Timeline** — per-thread RUNNING / READY / BLOCKED state lanes.

**Source file:** `core/presentation/screens/components/timeline_canvas.py`

---

## 2. Probe-Side Data Collection

All CPU Dashboard data is emitted by `ztracer_probe_mod.c` every
`CONFIG_ZTRACER_PROBE_MOD_INTERVAL_MS` (default 1000 ms) — the probe's single
shared sampling interval for all polled `perf_*` events, except context-switch events which are pushed by the Zephyr kernel on every
preemption.

### 2.1 Events

| Event | arg0 | arg1 | Mode | Zephyr API |
|---|---|---|---|---|
| `perf_cpu_load` | cpu_id | load% | Poll | `cpu_load_metric_get()` |
| `perf_cpu_exec` | cpu_id | KCycles | Poll | `k_thread_runtime_stats_cpu_get()` |
| `perf_cpu_total` | cpu_id | KCycles | Poll | same |
| `perf_cpu_inst` | cpu_id | inst_count | Poll | estimated (QEMU) / `PMICNTR_EL0` (silicon) |
| `perf_sys_util` | util% | 0 | Poll | `k_thread_runtime_stats_all_get()` |
| `perf_thread_util` | thread_idx | util% | Poll | `k_thread_runtime_stats_get()` |
| `perf_thread_cpu` | cpu_id | thread_idx | Poll | `thread->base.cpu` |
| `perf_migration` | new_cpu_id | thread_idx | Poll | CPU change detection |
| `perf_tid_map` | thread_idx | tid lo32 | Poll | `k_thread_foreach()` |
| `perf_tname0..3` | thread_idx | 4-byte chunk | Poll | `k_thread_name_get()` |
| `thread_switched_in/out` | cpu_id | thread_id | **Push** | Zephyr CTF hook |

### 2.2 Wall-Clock Denominator Fix

`k_thread_runtime_stats_all_get().total_cycles` is **not** wall-clock time — it sums
non-idle thread cycles only (~470K/s at idle). Using it as the utilization denominator
produces `127M / 470K = 27,000%`, clamped to 100% for every thread regardless of actual
load. The probe uses `k_cycle_get_64()` (reads `CNTPCT_EL0`, fixed ~62.5 MHz on
Cortex-A53) as the true elapsed-time denominator:

```c
uint64_t wall_now   = k_cycle_get_64();
uint64_t delta_wall = wall_now - zt_wall_prev;

/* Per-thread utilization — correct at any load level */
uint32_t util = (uint32_t)((de * 100ULL) / delta_wall);
emit("perf_thread_util", i, MIN(util, 100U));

/* System-wide utilization across all CPUs */
uint32_t sys_util = (uint32_t)(
    (delta_total * 100ULL) / (delta_wall * CONFIG_MP_MAX_NUM_CPUS));
emit("perf_sys_util", MIN(sys_util, 100U), 0U);
```

### 2.3 Cycle Scaling

Raw cycle counts are divided by `ZT_CYCLES_SCALE = 1000` before emission (KCycles).
A uint32 at 4 GHz wraps in ~1 s; KCycles extends the wrap-free window to ~19 hours.
The visualizer recovers the trace-window delta as `(last − first) × 1000`.

### 2.4 Thread-Name Chunking

The CTF `named_event` name field is 20 bytes. Emitting a 16-char thread name as a single
event would overflow it. Names are split into up to four 4-byte packed uint32 chunks and
reassembled host-side:

```c
emit("perf_tname0", idx, packed_bytes_0_3);   /* bytes  0..3  */
emit("perf_tname1", idx, packed_bytes_4_7);   /* bytes  4..7  */
emit("perf_tname2", idx, packed_bytes_8_11);  /* bytes  8..11 */
emit("perf_tname3", idx, packed_bytes_12_15); /* bytes 12..15 */
```

### 2.5 CTF Patch Dependency

The standard Zephyr CTF subsystem does not include `cpu_id` or `prio` in
`thread_switched_in/out`. Without the patch, the visualizer falls back to Strategy 3
(polling-based, lower temporal resolution).

### 2.6 Required Kconfig

| Option | Purpose |
|---|---|
| `CONFIG_CPU_LOAD_METRIC=y` | Enables `cpu_load_metric_get()` |
| `CONFIG_THREAD_RUNTIME_STATS=y` | Enables per-thread cycle counters |
| `CONFIG_SCHED_THREAD_USAGE=y` | Required by `k_thread_runtime_stats_get()` |
| `CONFIG_THREAD_NAME=y` | Enables `k_thread_name_get()` |
| `CONFIG_THREAD_MONITOR=y` | Enables `k_thread_foreach()` |
| `CONFIG_MP_MAX_NUM_CPUS` | Number of cores (auto-detected by the visualizer from the trace; no manual `NUM_CPUS` match needed — see §4.6) |

---

## 3. Component Hierarchy

```
MainWindow
└── TimelineCanvas (QWidget)                    [timeline_canvas.py]
    ├── _TimeAxisWidget (top ruler, 44 px)
    └── QSplitter (Qt.Vertical) — independently resizable sections
        ├── CpuCoresSection                     [timeline_canvas.py]
        │   ├── _CpuCoresYAxis (frozen left panel, 155 px)
        │   └── _SectionView (QGraphicsView, horizontally synchronized)
        ├── CpuLoadSection                      [timeline_canvas.py]
        │   ├── _CpuLoadYAxis
        │   └── _SectionView
        ├── CpuFreqSection  [FUTURE]            [timeline_canvas.py]
        │   └── placeholder
        ├── RangeSelectionSection               [timeline_canvas.py]
        │   └── _SectionView
        └── ThreadStateCanvas (QWidget)         [thread_state_canvas.py]
            ├── _ThreadPickerBar (10 combo boxes)
            ├── _ThreadStatesYAxis (frozen left panel)
            └── _LaneCanvas (QOpenGLWidget)

MainWindow
├── ThreadLegend (QWidget)                      [thread_legend.py]
├── DetailsPanel (QWidget)                      [details_panel.py]
└── EventsGrid (QWidget)                        [events_grid.py]
```

**Key design principle:** Each section owns its own scene coordinate space starting at Y=0.
Adding a new section requires only inserting a new `_TimelineSection` subclass into the
`QSplitter` — all surrounding sections reflow automatically. No hardcoded cross-section
Y coordinates exist.

---

## 4. CPU Core Lanes
<img width="1426" height="132" alt="image" src="https://github.com/user-attachments/assets/d4bb576a-84a6-4fed-903a-fddaaf074874" />

### 4.1 Data Model

Every thread execution block is a `Segment` object:

```python
# core/domain/models/trace.py
class Segment:
    __slots__ = (
        'start_time', 'end_time', 'core_id',
        'thread_idx', 'label', 'color', 'is_cpu_row',
    )
```

| Field | Type | Description |
|-------|------|-------------|
| `start_time` | `float` | Relative seconds from trace start |
| `end_time` | `float` | Relative seconds from trace start |
| `core_id` | `int` | CPU core index (0-based) |
| `thread_idx` | `int` | Stable sequential thread index |
| `label` | `str` | Thread name (e.g., `cam_encoder`) |
| `color` | `str` | Pre-computed hex color string |
| `is_cpu_row` | `bool` | `True` for CPU lane segments |

### 4.2 Layout Constants

```python
# timeline_canvas.py
_SIDEBAR_W      = 155      # px — frozen left label panel width
_Y_SCALE        = 55.0     # pixels per scene-unit (vertical)
_CPU_ROW_H      = 0.52     # scene-units per CPU lane
_CPU_LANE_PAD   = 0.08     # scene-units of vertical padding between lanes
```

With `NUM_CPUS = 2`, the total CPU Cores section height is:
```
height = NUM_CPUS x (_CPU_ROW_H + _CPU_LANE_PAD) x _Y_SCALE
       = 2 x (0.52 + 0.08) x 55.0
       = 66 px
```

### 4.3 Thread Color Assignment

```python
# core/domain/models/trace.py
def thread_color(thread_idx: int) -> str:
    golden_angle = 137.508
    hue = (float(thread_idx) * golden_angle) % 360.0
    saturation = 38.0 + float((thread_idx * 13) % 14)   # 38–51%
    lightness  = 65.0 + float((thread_idx * 9)  % 10)   # 65–74%
    return _hsl_to_hex(hue, saturation, lightness)
```

**Golden-angle hue spacing** ensures at least 50 thread IDs receive visually distinct colors.
**Muted saturation/lightness** keeps colors readable on the dark background.

**Canonical rule:** `thread_color()` is defined in `trace.py` and imported everywhere.
Never redefine it in another file.

### 4.4 Segment-Building Strategies

`build_trace_data()` in `strategies.py` selects the best available strategy:

| Strategy | Condition | Result |
|----------|-----------|--------|
| **1** (Best) | `thread_switched_in/out` + `perf_tid_map` + CPU IDs | True per-core lanes with accurate thread names |
| **2** | `thread_switched_in/out` + CPU IDs (no probe) | Per-core lanes, thread names from native events |
| **3** | `perf_thread_cpu` polling | Approximate lanes (polling granularity) |
| **4** | `thread_switched_in/out` + `perf_tid_map` (no CPU IDs) | Lanes without per-core attribution |
| **5** | `thread_switched_in/out` only | Minimal lanes |
| **6** | No events | Empty result |

**Strategy 1 auto-assignment fix:** Threads that have context-switch events but no
`perf_tid_map` entry (e.g., threads running exclusively on CPU 2 when the probe only polls
CPUs 0 and 1) are automatically assigned new indices above the probe-assigned range. Their
names are resolved from the `name` field in `thread_switched_in/out` events.

### 4.5 Rendering Pipeline

```
TraceData.segments (sorted by start_time)
    ↓ query_segments_in_range(t_start, t_end)  [O(log N + K)]
    ↓ For each Segment with core_id == cpu_id:
        ↓ Compute pixel rect: x = (start_time - t_start) × scale_x
        ↓ Fill QRectF with segment.color
        ↓ If width > 40px: draw thread name label (truncated)
        ↓ If segment is selected: draw highlight border
```

**Pixel culling:** Segments narrower than `0.5` logical pixels are skipped entirely.

### 4.6 SMP Configuration

CPU core count is **auto-detected from the trace** at parse time by `_detect_n_cpus()`
in `strategies.py` and stored in `TraceData.n_cpus`. No manual configuration is required.

| File | Role |
|------|------|
| `core/domain/parsers/strategies.py` | `_detect_n_cpus()` — scans `thread_switched_in/out` + `perf_cpu_load` events; stores result in `TraceData.n_cpus` |
| `core/domain/models/trace.py` | `TraceData.n_cpus: int = 2` — detected value; default 2 before trace load |
| `core/presentation/themes/dark_theme.py` | `NUM_CPUS = 2` — UI default only (initial widget sizing before a trace is loaded) |
| `zTracer/prj.conf` | `CONFIG_MP_MAX_NUM_CPUS` — firmware compile-time constant; **not read by the visualizer** |

**CPU lane colors** (from `CPU_COLORS` in `dark_theme.py`):

| CPU | Color | Hex |
|-----|-------|-----|
| CPU 0 | Blue | `#58a6ff` |
| CPU 1 | Green | `#3fb950` |
| CPU 2 | Yellow | `#e3b341` |
| CPU 3 | Red | `#f85149` |

---

## 5. CPU Load Section
<img width="1431" height="148" alt="image" src="https://github.com/user-attachments/assets/edddaa51-55ba-406a-9023-1c4d40541d82" />

### 5.1 Data Source

```python
# core/domain/models/trace.py
@property
def cpu_load_events(self) -> List[tuple]:
    return self.events.get('perf_cpu_load', [])
    # Each event: (ts: float, cpu_id: int, load_pct: float)
```

The probe emits `perf_cpu_load` events every `CONFIG_ZTRACER_PROBE_MOD_INTERVAL_MS`
(default 1000 ms) — the same shared probe sampling interval used for all other polled
`perf_*` events. Each event carries the CPU utilization percentage for one core since
the last sample.

### 5.2 Per-Core Average Load

```python
# core/domain/models/trace.py
def cpu_avg_load(self, cpu_id: int) -> Optional[float]:
    loads = [ld for ts, cid, ld in self.cpu_load_events if cid == cpu_id]
    return sum(loads) / len(loads) if loads else None
```

### 5.3 Layout Constants

```python
_LOAD_H_SU      = 2.5    # scene-units for load section height (total)
_LOAD_MARGIN_SU = 0.6    # scene-units reserved at top for header + legend (~33 px)
_LOAD_CHART_SU  = 1.8    # scene-units for the active percentage scale (~99 px)
```

### 5.4 Rendering

- **Visualization:** `QPolygonF` drawn from `(ts, load_pct)` pairs.
- **Per-core color:** Uses `CPU_COLORS[cpu_id]` from `dark_theme.py`.
- **Y-axis ticks:** 0%, 10%, 20%, … 100% drawn on the frozen left panel.
- **Y-axis alignment:** Both the left Y-axis labels and the right load curves use the same
  formula, guaranteeing pixel-perfect alignment at all resolutions.

### 5.5 Range Summary Integration

When a range `[t0, t1]` is selected, the load section contributes to the range summary:

```python
for cpu_id in range(td.n_cpus):   # uses trace-detected core count
    loads = [ld for ts, cid, ld in td.cpu_load_events
             if cid == cpu_id and t0 <= ts <= t1]
    if loads:
        lines.append(f'CPU{cpu_id} avg load : {sum(loads)/len(loads):.1f}%')
```

---

## 6. CPU Frequency Section

> **Status: FUTURE / NOT IMPLEMENTED**

The `CpuFreqSection` widget exists as a placeholder in `timeline_canvas.py` with the
correct height allocation (`_FREQ_H_SU = 0.7` scene-units). No parsing logic for
`perf_cpu_freq` events exists yet.

**Intended design when implemented:**

| Aspect | Intended Behavior |
|--------|-------------------|
| **Data Source** | `perf_cpu_freq` events: `(ts: float, cpu_id: int, freq_hz: int)` |
| **Visualization** | Step-function line chart showing clock frequency scaling per core |
| **Analysis Purpose** | Correlate CPU frequency scaling (DVFS) with load spikes and latency |

---

## 7. Range Selection

> **Post-Process only.** Range Selection is not available in Live Streaming
> Mode. See `docs/02-system-architecture.md` §2.7.3.

<img width="1428" height="228" alt="image" src="https://github.com/user-attachments/assets/267c95d1-f696-4889-af84-f8c2e346dfac" />

### 7.1 Selection Model

The selection state lives **exclusively** in `TimelineViewModel` (Single Source of Truth):

```python
# core/presentation/viewmodels/timeline_viewmodel.py
sel_start:   Optional[float]   # First click timestamp (seconds)
sel_end:     Optional[float]   # Second click timestamp (seconds)
sel_preview: Optional[float]   # Mouse hover preview line position
```

No local copies exist in any `_SectionView`.

### 7.2 Interaction Flow

```
User clicks once  → vm.sel_start = t0; vm.sel_end = None
User moves mouse  → vm.sel_preview = t_hover (dashed preview line)
User clicks again → vm.sel_end = t1; _compute_range_summary() called
```

**Flag-mode gating:** `_SectionView.mousePressEvent` checks `vm.flag_mode_active` before
executing selection logic. When `flag_mode_active` is `False`, all selection interactions
are bypassed.

### 7.3 Range Summary Metrics

```python
# timeline_canvas.py
def _compute_range_summary(t0, t1, td, visible=None) -> List[str]:
```

| Metric | Calculation |
|--------|-------------|
| Duration | `t1 - t0` |
| Context switches | Count of `thread_switched_in` events in `[t0, t1]` |
| Per-core avg load | Average of `perf_cpu_load` events in `[t0, t1]` per CPU |
| Migrations | Count of `perf_migration` events in `[t0, t1]` |
| Heap alloc at t1 | `td.heap_alloc_at_ts(t1)` — most recent `perf_heap_alloc` ≤ t1 |
| Top 4 threads | Segments overlapping `[t0, t1]`, sorted by execution time |

### 7.4 Visual Constants

```python
_SEL_H_SU        = 3.8          # scene-units for selection section height
_SEL_FILL        = '#e05252'    # selection fill color
_SEL_ALPHA       = 22           # fill alpha (semi-transparent)
_SEL_LINE_COLOR  = '#e05252'    # selection start/end flag color
_PREV_LINE_COLOR = '#e05252'    # preview line color
_PREV_LINE_ALPHA = 80           # preview line alpha
```

---

## 8. Thread State Timeline

> **Post-Process only.** The Thread State Timeline (lanes and hover
> tooltips) is not available in Live Streaming Mode. See
> `docs/02-system-architecture.md` §2.7.3.

<img width="1482" height="481" alt="image" src="https://github.com/user-attachments/assets/2e30e2ad-2b35-4e28-9053-c4d2192ea45e" />

### 8.1 Layout

```
_ThreadPickerBar (10 QComboBox widgets)
_ThreadStatesYAxis (frozen left panel, 155 px)
_LaneCanvas (QOpenGLWidget)
```

**Source file:** `core/presentation/screens/components/thread_state_canvas.py`

### 8.2 Constants

```python
MAX_SLOTS:        int   = 10      # Maximum simultaneously visible thread lanes
LOD_THRESHOLD_S:  float = 0.100  # 100 ms — LOD switch threshold
LANE_H:           int   = 16     # Lane height in logical pixels
LANE_GAP:         int   = 2      # Gap between lanes
THREAD_HEADER_H:  int   = 22     # Height for '> Thread States' header
THREAD_ROW_H:     int   = 19     # LANE_H + LANE_GAP + SEP_H
```

### 8.3 State Constants and Colors

```python
# core/domain/models/thread_state.py
STATE_BLOCKED:   int = 0   # Generic blocked (backward compat / unknown cause)
STATE_READY:     int = 1   # Thread is runnable but not yet scheduled
STATE_RUNNING:   int = 2   # Thread is executing on a CPU core
STATE_SLEEPING:  int = 3   # Blocked on a timeout (k_sleep)
STATE_PENDING:   int = 4   # Blocked on a sync object (semaphore / mutex)
STATE_SUSPENDED: int = 5   # k_thread_suspend() called
STATE_DEAD:      int = 6   # k_thread_abort() / natural exit

# thread_state_canvas.py
COLOR_RUNNING   = '#3fb950'   # Green      -- executing on CPU
COLOR_READY     = '#9ec820'   # Yellow-green -- in ready queue / preempted
COLOR_BLOCKED   = '#58a6ff'   # Soft blue  -- generic block (backward compat)
COLOR_SLEEPING  = '#1f6feb'   # Royal blue -- timed sleep (k_sleep_enter)
COLOR_PENDING   = '#f0883e'   # Orange     -- blocked on mutex/semaphore
COLOR_SUSPENDED = '#a371f7'   # Purple     -- k_thread_suspend()
COLOR_DEAD      = '#8b949e'   # Grey       -- aborted / terminated
COLOR_TRACK     = '#1a1e26'   # Empty track background (Overview Mode)
```

### 8.4 Level of Detail (LOD)

| Mode | Condition | Rendering |
|------|-----------|-----------|
| **Overview Mode** | Visible window > 100 ms | Empty tracks only (no state blocks) |
| **Detail Mode** | Visible window ≤ 100 ms | Full state blocks + state name labels |

This prevents visual clutter at wide zoom levels and enables high-density rendering at
microsecond zoom.

### 8.5 State Transition Rules

| Event | Rule | New State | Notes |
|-------|------|-----------|-------|
| `k_sleep_enter` (or any `BLOCKING_EVENTS`) | Rule 0 | — | Stored in `pending_blocking_event` register |
| `thread_sched_ready` | Rule 1 | `READY` | Thread is now runnable |
| `thread_switched_in` | Rule 2 | `RUNNING` | Thread begins executing |
| `thread_switched_out` + pending event | Rule 3a | `BLOCKED` | Pending event consumed |
| `thread_switched_out` + no pending event | Rule 3b | `READY` | Preempted |

**Blocking events** (stored in `pending_blocking_event` register):
```python
BLOCKING_EVENTS: frozenset = frozenset({
    'mutex_lock_blocking',
    'semaphore_take_blocking',
    'k_sleep_enter',
})

Each event maps to a specific state via `BLOCKING_EVENT_STATE`:
- `k_sleep_enter` -> `STATE_SLEEPING`
- `mutex_lock_blocking` / `semaphore_take_blocking` -> `STATE_PENDING`
```

### 8.6 Slot Management

- `ThreadStateViewModel.active_slots`: Fixed list of exactly `MAX_SLOTS` TIDs.
- Initialized to the Top-10 threads ranked by cumulative READY wait time.
- `swap_lane(slot_idx, new_tid)`: Replaces one lane without affecting others.
- `all_threads_ranked`: Full pre-sorted list from `ThreadStateMachine.ranked_threads()`.

### 8.7 Viewport Synchronization

`set_viewport(t_start, t_end)` is called by the parent `TimelineCanvas` whenever the user
zooms or pans. `scale_x` and `offset_x` are computed dynamically inside `paintGL()` from
the actual widget width, making the coordinate mapping immune to construction-time
stale-width bugs.

### 8.8 Call Timeline Tooltip (Function Tracing)

When `CONFIG_ZTRACER_FN_TRACE_APP=y` is set and the firmware is compiled with
`-finstrument-functions` on a target source file, the Thread State Timeline tooltip shows
a **deterministic nested call tree** instead of a statistical sampling result.

**How it works:**

1. `perf_fn_enter` and `perf_fn_exit` events are collected from the trace and pre-sorted
   by timestamp at trace-load time (O(N log N) once, in `set_trace_data()`).
2. On every hover over a RUNNING segment, `build_call_timeline()` is called with the
   current resolver. It filters events by TID, merges enter/exit in timestamp order, and
   runs a stack machine to produce a nested `FunctionFrame` tree.
3. `format_call_tree()` renders the tree as indented text with exact durations.
4. On every hover over a PENDING/SLEEPING segment, `find_open_frame_at()` finds the
   deepest open frame at the blocking timestamp, and `ancestor_chain()` builds the
   "Blocked inside" path.

**RUNNING segment tooltip example:**
```
RUNNING  [net_rx]  132.80ms

Call timeline (3 frames):
net_rx_fn  100ms
└ net_rx_process  90ms
  └ net_rx_decode  80ms

Events (2):
  29.601s  isr_enter
  29.601s  isr_exit
```

**PENDING segment tooltip example:**
```
PENDING  [net_rx]  12.30ms
Cause: mutex_lock_blocking
Blocked inside: net_rx_fn → net_rx_process
```

**Lazy symbol resolution:** Both `format_call_tree()` and `ancestor_chain()` accept
`resolver=self._resolver`. If a frame's stored name is a raw hex address and the resolver
is configured, the name is resolved at display time. This means function names are correct
regardless of whether the ELF was loaded before or after the trace.

**ELF loading paths:**
- **Option A:** `File → Set ELF path…` in the main window.
- **Option B:** Load ELF in Heap Profiler + click "Resolve Symbols" — auto-syncs via
  `HeapProfilerPanel.elf_resolved` signal → `MainWindow._on_heap_elf_resolved()`.

**Required Kconfig:**
```kconfig
CONFIG_TRACING_ASYNC=y          # Required — SYNC mode blocks every fn call on UART write
CONFIG_TRACING_BUFFER_SIZE=4096 # Larger buffer for fn enter/exit event bursts
CONFIG_ZTRACER_FN_TRACE_APP=y   # Tier 1: instrument one source file
```

**Source files:**
- `ztracer_probe/ztracer_fn_trace.c` — firmware hooks
- `domain/analytics/call_timeline.py` — stack machine + query helpers
- `presentation/screens/components/thread_state_canvas.py` — tooltip integration

---

## 9. Side Panels

### 9.1 Thread Legend
<img width="211" height="473" alt="image" src="https://github.com/user-attachments/assets/a90f3c39-7778-49eb-90bf-23e2a5fd2861" />

**Source file:** `core/presentation/screens/components/thread_legend.py`

- Displays a color swatch + thread name for every thread in `TraceData.thread_name_map`.
- Colors are computed via `thread_color(thread_idx)` — identical to the CPU lane colors.
- Clicking a thread in the legend highlights its segments in the CPU Cores section.


### 9.2 Details Panel
<img width="234" height="411" alt="image" src="https://github.com/user-attachments/assets/b7a512d5-450d-4222-863c-7a45c747d00b" />

**Source file:** `core/presentation/screens/components/details_panel.py`

Displays contextual information for the currently selected timeline segment:

**Thread Level metrics:**
- Thread name, index, CPU core, duration
- Utilization percentage (`perf_thread_util`)
- Priority (`perf_thread_prio`)
- Migration count at timestamp

**System Wide metrics:**
- Per-core average load (iterates `range(td.n_cpus)` — auto-detected core count)
- Total migrations for the thread
- Exec cycles and total cycles for the core

**Trace metadata:**
- Total duration, total events, thread count


### 9.3 Signal Wiring

```python
# Segment click → Details Panel
_SectionView.segment_clicked → TimelineViewModel.segment_selected → DetailsPanel._on_segment_selected

# Range selection → Details Panel
_SectionView.selection_changed → TimelineViewModel.selection_changed → DetailsPanel._on_range_selected

# Viewport change → all sections repaint
TimelineViewModel.viewport_changed → all _SectionView instances
```

---

## 10. Event Table
<img width="1558" height="400" alt="image" src="https://github.com/user-attachments/assets/764d0a3a-cb98-475d-9a3f-adf37f2e1fce" />

**Source file:** `core/presentation/screens/components/events_grid.py`

### 10.1 Columns

| Column | Content |
|--------|---------|
| Timestamp | Relative seconds from trace start |
| Event Name | CTF event type (e.g., `thread_switched_in`) |
| Thread | Thread name or hex TID |
| CPU | Core ID |
| Details | Key-value pairs from the event args block |

### 10.2 Sorting and Filtering

- Default sort: chronological (ascending timestamp).
- Column-click sorting via `QSortFilterProxyModel`.
- Text filter box for event name or thread name substring matching.

### 10.3 Viewport Synchronization

When the user selects a range `[t0, t1]` on the timeline, the Events Grid filters to show
only events within that range. Clicking a row in the Events Grid scrolls the timeline to
that event's timestamp.

> **Note:** The Events Grid is disabled in Live Streaming Mode to avoid per-tick table
> overhead.


---

## 11. Viewport Synchronization

All `_SectionView` instances share a single `TimelineViewModel`. Any zoom or pan on any
section updates the shared ViewModel, which propagates to all other sections via the
`viewport_changed` signal.

```mermaid
graph LR
    USER["User zoom/pan"] --> SV["_SectionView\n(any section)"]
    SV --> VM["TimelineViewModel\nviewport_changed signal"]
    VM --> SV0["CpuCoresSection\n_SectionView"]
    VM --> SV1["CpuLoadSection\n_SectionView"]
    VM --> SV2["RangeSelectionSection\n_SectionView"]
    VM --> TSC["ThreadStateCanvas\nset_viewport()"]
```

### 11.1 Zoom Controls

| Action | Keyboard / Mouse | Behavior |
|--------|-----------------|----------|
| Zoom In | `+` button or scroll up | Divide visible range by `ZOOM_IN_FACTOR = 2.0` (halves the range) |
| Zoom Out | `-` button or scroll down | Divide visible range by `ZOOM_OUT_FACTOR = 0.5` (doubles the range) |
| Fit | `Fit` button | Reset viewport to full trace duration |
| Pan Left | `◄ Pan` button | Shift left by `PAN_FRACTION = 20%` of range |
| Pan Right | `Pan ►` button | Shift right by `PAN_FRACTION = 20%` of range |
| Jump to Start | `◄◄ Start` button | Set `t_start = 0` |
| Jump to End | `End ►►` button | Set `t_end = total_duration` |

### 11.2 Minimum Range

```python
MIN_RANGE_S = 1e-4   # 100 µs — minimum visible time range
```

Prevents zooming in beyond 100 µs, which would cause rendering artifacts.

---

## 12. Performance Optimizations

| Optimization | Location | Description |
|---|---|---|
| Binary search viewport query | `TraceData.query_segments_in_range()` | O(log N + K) instead of O(N) scan |
| `__slots__` on `Segment` | `domain/models/trace.py` | Minimizes per-object memory overhead |
| Pixel culling | `_SectionView.paintEvent()` | Skips segments < 0.5 px wide |
| LOD threshold | `ThreadStateViewModel` | Overview Mode avoids rendering thousands of tiny blocks |
| `QOpenGLWidget` for lanes | `thread_state_canvas.py` | GPU-accelerated rendering for dense state timelines |
| Pre-sorted segments | `TraceData.segments` | Sorted by `start_time` at parse time |
| `QSortFilterProxyModel` | Events Grid | Sorting/filtering without modifying the underlying model |
| Streaming 1 MB block reader | `line_tokenizer.py` | Constant ~50 MB memory footprint for 1–5 GB trace files |

---

## 13. Configuration Reference

### 13.1 Visual Constants (dark_theme.py)

| Constant | Value | Description |
|----------|-------|-------------|
| `NUM_CPUS` | `2` | UI default (initial sizing before trace load); actual count from `TraceData.n_cpus` |
| `CPU_COLORS` | `['#58a6ff', '#3fb950', '#e3b341', '#f85149']` | Per-core lane colors |
| `ZOOM_IN_FACTOR` | `2.0` | Zoom in multiplier |
| `ZOOM_OUT_FACTOR` | `0.5` | Zoom out multiplier |
| `PAN_FRACTION` | `0.20` | Pan step as fraction of visible range |
| `MIN_RANGE_S` | `1e-4` | Minimum visible time range (100 µs) |

### 13.2 Layout Constants (timeline_canvas.py)

| Constant | Value | Description |
|----------|-------|-------------|
| `_SIDEBAR_W` | `155` | Frozen left panel width (px) |
| `_Y_SCALE` | `55.0` | Pixels per scene-unit |
| `_CPU_ROW_H` | `0.52` | Scene-units per CPU lane |
| `_CPU_LANE_PAD` | `0.08` | Scene-units of padding between lanes |
| `_LOAD_H_SU` | `2.5` | Load section height (scene-units) |
| `_FREQ_H_SU` | `0.7` | Freq section height (scene-units, placeholder) |
| `_SEL_H_SU` | `3.8` | Selection section height (scene-units) |

### 13.3 Thread State Constants (thread_state_canvas.py)

| Constant | Value | Description |
|----------|-------|-------------|
| `MAX_SLOTS` | `10` | Maximum visible thread state lanes |
| `LOD_THRESHOLD_S` | `0.100` | Detail Mode threshold (100 ms) |
| `LANE_H` | `16` | Lane height (px) |
| `LANE_GAP` | `2` | Gap between lanes (px) |
| `MIN_PX` | `0.5` | Pixel culling threshold |

---

## 14. Diagnostic Workflows

### 14.1 CPU Saturation

1. Open the **CPU Load Section**.
2. Look for sustained 100% load on all cores.
3. Use **Range Selection** to compute average load over the saturated window.
4. Check the **Top 4 threads** in the range summary to identify the dominant thread.

### 14.2 Scheduling Imbalance

1. Compare per-core load curves in the **CPU Load Section**.
2. If one core is at 100% while others are idle, the workload is not distributed.
3. Check thread migration count in the range summary.
4. Inspect the **CPU Core Lanes** to see which threads are pinned to which cores.

### 14.3 Scheduling Latency

1. Zoom into the **Thread State Timeline** to Detail Mode (< 100 ms window).
2. Find a thread that transitions from BLOCKED → READY but stays in READY for a long time.
3. The READY duration is the scheduling latency.
4. Use `ThreadStateMachine.ready_wait_time(tid)` to compute cumulative READY time.

### 14.4 Blocking / Wakeup Behavior

1. In the **Thread State Timeline**, find a BLOCKED segment.
2. Check the `cause` field in the `StateSegment` (e.g., `k_sleep_enter`, `mutex_lock_blocking`).
3. Find the corresponding wakeup event in the **Events Grid**.

### 14.5 Priority Inversion

1. Find a high-priority thread stuck in READY while a low-priority thread is RUNNING.
2. Check if the low-priority thread holds a mutex that the high-priority thread is waiting for.
3. The `cause` field on the high-priority thread's BLOCKED segment will show `mutex_lock_blocking`.

---

## 15. Troubleshooting

### 15.1 Thread Names Show as "Thread N"

**Symptom:** Thread blocks in the CPU Core Lanes show generic names like `Thread 5`.

**Cause:** The trace was captured without the CTF patch, so `perf_tid_map` events are
missing. Strategy 2 or 5 is being used, which assigns auto-generated names.

**Fix:** Apply the CTF patch and rebuild the firmware:
```bash
git -C $ZEPHYR_BASE apply zTracer/zephyr_patches/ztracer_ctf_changes.patch
west build -p always
```

### 15.2 Thread State Timeline Shows No Blocks

**Symptom:** Thread State Timeline lanes are empty even in Detail Mode.

**Cause:** The `ThreadStateMachine` did not process the trace file. This happens when the
`ThreadStateWorker` fails silently.

**Fix:** Check the application log for errors from `ThreadStateWorker`. Ensure the trace
file contains `thread_switched_in/out` and `thread_sched_ready` events.

### 15.3 Range Selection Does Not Work

**Symptom:** Clicking on the timeline does not start a range selection.

**Cause:** `flag_mode_active` is `False`. Selection interactions are bypassed unless
Flag Mode is active.

**Fix:** Click the "Flag Mode" button in the toolbar to activate it.

### 15.4 CPU Load Section Shows No Curves

**Symptom:** The CPU Load section is empty.

**Cause:** The trace does not contain `perf_cpu_load` events. This happens when the probe
is disabled or the sampling period is too long relative to the trace duration.

**Fix:** Ensure `CONFIG_ZTRACER_PROBE_MOD_ENABLED=y` in `prj.conf` and that the trace
duration is at least `CONFIG_ZTRACER_PROBE_MOD_INTERVAL_MS` (default 1000 ms) — the
probe's shared sampling interval for all polled `perf_*` events.

### 15.5 Call Timeline Shows Hex Addresses Instead of Function Names

**Symptom:** The call timeline tooltip shows `0x40002de8` instead of function names like
`net_rx_fn`.

**Cause:** The ELF symbol resolver is not configured. The `ElfSymbolResolver` used by the
Thread State Canvas has no ELF path set, so `resolve(addr)` returns `f'0x{addr:08x}'`.

**Fix (Option A):** Use `File → Set ELF path…` in the main window to load the ELF directly.

**Fix (Option B):** Open the Heap Profiler (`Ctrl+H`), set the ELF path in the ELF field,
and click "Resolve Symbols". The `elf_resolved` signal automatically syncs the ELF path
to the CPU Dashboard resolver.

**Note:** The lazy resolution mechanism in `format_call_tree()` and `ancestor_chain()`
ensures that function names are resolved on the **next hover** after the ELF is loaded —
no trace reload is required.

### 15.6 Call Timeline Shows No Frames

**Symptom:** The RUNNING segment tooltip shows no "Call timeline" section at all.

**Cause:** Either `CONFIG_ZTRACER_FN_TRACE_APP=y` was not set in `prj.conf`, or the
target source file was not compiled with `-finstrument-functions` (check
`compile_commands.json`).

**Fix:**
```bash
# Verify -finstrument-functions is in compile_commands.json
python3 -c "
import json
data = json.load(open('build/compile_commands.json'))
for e in data:
    if 'dummy_network.c' in e.get('file', ''):
        print('finstrument:', 'finstrument-functions' in e['command'])
"
# Expected: finstrument: True
```
