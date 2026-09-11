<!-- SPDX-License-Identifier: Apache-2.0 -->

# 4a. CPU Dashboard — Technical Overview

---

## Table of Contents

1. [Overview](#1-overview)
2. [Component Hierarchy](#2-component-hierarchy)
3. [CPU Core Lanes](#3-cpu-core-lanes)
4. [CPU Load Section](#4-cpu-load-section)
5. [CPU Frequency Section](#5-cpu-frequency-section)
6. [Range Selection](#6-range-selection)
7. [Thread State Timeline](#7-thread-state-timeline)
8. [Side Panels](#8-side-panels)
9. [Event Table](#9-event-table)
10. [Viewport Synchronization](#10-viewport-synchronization)
11. [Performance Optimizations](#11-performance-optimizations)
12. [Configuration Reference](#12-configuration-reference)
13. [Diagnostic Workflows](#13-diagnostic-workflows)
14. [Troubleshooting](#14-troubleshooting)

---

## 1. Overview

The CPU Dashboard is the primary visualization surface of the zTracer System Analyzer.
It renders a multi-section, horizontally-synchronized timeline that shows:

- **CPU Core Lanes** — which thread ran on which core at every moment.
- **CPU Load Curves** — per-core utilization percentage over time.
- **CPU Frequency** — *(Future / Not Implemented)* placeholder section.
- **Range Selection** — two-click selection with a statistical summary panel.
- **Thread State Timeline** — per-thread RUNNING / READY / BLOCKED state lanes.

> *[Screenshot: Full CPU Dashboard showing CPU Core Lanes, Load Curves, and Thread State Timeline]*

**Source file:** `core/presentation/screens/components/timeline_canvas.py` (1276 lines)

---

## 2. Component Hierarchy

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

## 3. CPU Core Lanes
<img width="1621" height="195" alt="image" src="https://github.com/user-attachments/assets/ebbdb076-8c57-4166-a0cd-8090baf48cf7" />


### 3.1 Data Model

Every thread execution block is a `Segment` object:

```python
# core/domain/models/trace.py
class Segment:
    __slots__ = (
        'start_time', 'end_time', 'core_id',
        'thread_idx', 'priority', 'label', 'color', 'is_cpu_row',
    )
```

| Field | Type | Description |
|-------|------|-------------|
| `start_time` | `float` | Relative seconds from trace start |
| `end_time` | `float` | Relative seconds from trace start |
| `core_id` | `int` | CPU core index (0-based) |
| `thread_idx` | `int` | Stable sequential thread index |
| `priority` | `int` | Zephyr thread priority at time of segment |
| `label` | `str` | Thread name (e.g., `cam_encoder`) |
| `color` | `str` | Pre-computed hex color string |
| `is_cpu_row` | `bool` | `True` for CPU lane segments |

### 3.2 Layout Constants

```python
# timeline_canvas.py
_SIDEBAR_W      = 155      # px — frozen left label panel width
_Y_SCALE        = 55.0     # pixels per scene-unit (vertical)
_CPU_ROW_H      = 0.52     # scene-units per CPU lane
_CPU_LANE_PAD   = 0.08     # scene-units of vertical padding between lanes
```

With `NUM_CPUS = 3`, the total CPU Cores section height is:
```
height = NUM_CPUS × (_CPU_ROW_H + _CPU_LANE_PAD) × _Y_SCALE
       = 3 × (0.52 + 0.08) × 55.0
       = 99 px
```

### 3.3 Thread Color Assignment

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

### 3.4 Segment-Building Strategies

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

### 3.5 Rendering Pipeline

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

### 3.6 SMP Configuration

The number of CPU cores is controlled by two constants that must be kept in sync:

| File | Constant | Current Value |
|------|----------|---------------|
| `core/presentation/themes/dark_theme.py` | `NUM_CPUS` | `3` |
| `core/domain/parsers/strategies.py` | `NUM_CPUS` | `3` |
| `zTracer/prj.conf` | `CONFIG_MP_MAX_NUM_CPUS` | `3` |

**CPU lane colors** (from `CPU_COLORS` in `dark_theme.py`):

| CPU | Color | Hex |
|-----|-------|-----|
| CPU 0 | Blue | `#58a6ff` |
| CPU 1 | Green | `#3fb950` |
| CPU 2 | Yellow | `#e3b341` |
| CPU 3 | Red | `#f85149` |

---

## 4. CPU Load Section
<img width="1624" height="191" alt="image" src="https://github.com/user-attachments/assets/05c023bf-03be-4269-845d-ba3bb8e92f97" />


### 4.1 Data Source

```python
# core/domain/models/trace.py
@property
def cpu_load_events(self) -> List[tuple]:
    return self.events.get('perf_cpu_load', [])
    # Each event: (ts: float, cpu_id: int, load_pct: float)
```

The probe emits `perf_cpu_load` events every `CONFIG_ZTRACER_PROBE_MOD_PERIOD_MS` (default
2000 ms). Each event carries the CPU utilization percentage for one core since the last
sample.

### 4.2 Per-Core Average Load

```python
# core/domain/models/trace.py
def cpu_avg_load(self, cpu_id: int) -> Optional[float]:
    loads = [ld for ts, cid, ld in self.cpu_load_events if cid == cpu_id]
    return sum(loads) / len(loads) if loads else None
```

### 4.3 Layout Constants

```python
_LOAD_H_SU      = 2.5    # scene-units for load section height (total)
_LOAD_MARGIN_SU = 0.6    # scene-units reserved at top for header + legend (~33 px)
_LOAD_CHART_SU  = 1.8    # scene-units for the active percentage scale (~99 px)
```

### 4.4 Rendering

- **Visualization:** `QPolygonF` drawn from `(ts, load_pct)` pairs.
- **Per-core color:** Uses `CPU_COLORS[cpu_id]` from `dark_theme.py`.
- **Y-axis ticks:** 0%, 10%, 20%, … 100% drawn on the frozen left panel.
- **Y-axis alignment:** Both the left Y-axis labels and the right load curves use the same
  formula, guaranteeing pixel-perfect alignment at all resolutions.

> *[Screenshot: CPU Load Section showing per-core utilization curves over time]*

### 4.5 Range Summary Integration

When a range `[t0, t1]` is selected, the load section contributes to the range summary:

```python
for cpu_id in range(NUM_CPUS):
    loads = [ld for ts, cid, ld in td.cpu_load_events
             if cid == cpu_id and t0 <= ts <= t1]
    if loads:
        lines.append(f'CPU{cpu_id} avg load : {sum(loads)/len(loads):.1f}%')
```

---

## 5. CPU Frequency Section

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

## 6. Range Selection
<img width="1622" height="264" alt="image" src="https://github.com/user-attachments/assets/8cdfc780-779e-4410-8e6c-ede36607feda" />


### 6.1 Selection Model

The selection state lives **exclusively** in `TimelineViewModel` (Single Source of Truth):

```python
# core/presentation/viewmodels/timeline_viewmodel.py
sel_start:   Optional[float]   # First click timestamp (seconds)
sel_end:     Optional[float]   # Second click timestamp (seconds)
sel_preview: Optional[float]   # Mouse hover preview line position
```

No local copies exist in any `_SectionView`.

### 6.2 Interaction Flow

```
User clicks once  → vm.sel_start = t0; vm.sel_end = None
User moves mouse  → vm.sel_preview = t_hover (dashed preview line)
User clicks again → vm.sel_end = t1; _compute_range_summary() called
```

**Flag-mode gating:** `_SectionView.mousePressEvent` checks `vm.flag_mode_active` before
executing selection logic. When `flag_mode_active` is `False`, all selection interactions
are bypassed.

### 6.3 Range Summary Metrics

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

> *[Screenshot: Range Selection showing the red selection overlay and the Range Summary panel]*

### 6.4 Visual Constants

```python
_SEL_H_SU        = 3.8          # scene-units for selection section height
_SEL_FILL        = '#e05252'    # selection fill color
_SEL_ALPHA       = 22           # fill alpha (semi-transparent)
_SEL_LINE_COLOR  = '#e05252'    # selection start/end flag color
_PREV_LINE_COLOR = '#e05252'    # preview line color
_PREV_LINE_ALPHA = 80           # preview line alpha
```

---

## 7. Thread State Timeline
<img width="1625" height="318" alt="image" src="https://github.com/user-attachments/assets/9a215b5d-a65c-494b-9e66-69ccb5b7f029" />

### 7.1 Layout

```
_ThreadPickerBar (10 QComboBox widgets)
_ThreadStatesYAxis (frozen left panel, 155 px)
_LaneCanvas (QOpenGLWidget)
```

**Source file:** `core/presentation/screens/components/thread_state_canvas.py`

### 7.2 Constants

```python
MAX_SLOTS:        int   = 10      # Maximum simultaneously visible thread lanes
LOD_THRESHOLD_S:  float = 0.100  # 100 ms — LOD switch threshold
LANE_H:           int   = 16     # Lane height in logical pixels
LANE_GAP:         int   = 2      # Gap between lanes
THREAD_HEADER_H:  int   = 22     # Height for '> Thread States' header
THREAD_ROW_H:     int   = 19     # LANE_H + LANE_GAP + SEP_H
```

### 7.3 State Constants and Colors

```python
# core/domain/models/thread_state.py
STATE_BLOCKED: int = 0   # Thread is waiting (mutex, semaphore, sleep, etc.)
STATE_READY:   int = 1   # Thread is runnable but not yet scheduled
STATE_RUNNING: int = 2   # Thread is executing on a CPU core

# thread_state_canvas.py
COLOR_RUNNING = '#3fb950'   # Green
COLOR_READY   = '#9ec820'   # Yellow-green
COLOR_BLOCKED = '#58a6ff'   # Blue
COLOR_TRACK   = '#1a1e26'   # Empty track background (Overview Mode)
```

> *[Screenshot: Thread State Timeline in Detail Mode showing RUNNING (green), READY (yellow-green), and BLOCKED (blue) blocks]*

### 7.4 Level of Detail (LOD)

| Mode | Condition | Rendering |
|------|-----------|-----------|
| **Overview Mode** | Visible window > 100 ms | Empty tracks only (no state blocks) |
| **Detail Mode** | Visible window ≤ 100 ms | Full state blocks + state name labels |

This prevents visual clutter at wide zoom levels and enables high-density rendering at
microsecond zoom.

### 7.5 State Transition Rules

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
    'thread_sched_pend',
    'k_sleep_enter',
})
```

### 7.6 Slot Management

- `ThreadStateViewModel.active_slots`: Fixed list of exactly `MAX_SLOTS` TIDs.
- Initialized to the Top-10 threads ranked by cumulative READY wait time.
- `swap_lane(slot_idx, new_tid)`: Replaces one lane without affecting others.
- `all_threads_ranked`: Full pre-sorted list from `ThreadStateMachine.ranked_threads()`.

### 7.7 Viewport Synchronization

`set_viewport(t_start, t_end)` is called by the parent `TimelineCanvas` whenever the user
zooms or pans. `scale_x` and `offset_x` are computed dynamically inside `paintGL()` from
the actual widget width, making the coordinate mapping immune to construction-time
stale-width bugs.

---

## 8. Side Panels

### 8.1 Thread Legend

**Source file:** `core/presentation/screens/components/thread_legend.py`

- Displays a color swatch + thread name for every thread in `TraceData.thread_name_map`.
- Colors are computed via `thread_color(thread_idx)` — identical to the CPU lane colors.
- Clicking a thread in the legend highlights its segments in the CPU Cores section.

<img width="288" height="573" alt="image" src="https://github.com/user-attachments/assets/b94a7ec5-dda7-4e6c-a1aa-643b42ed4d0d" />

### 8.2 Details Panel

**Source file:** `core/presentation/screens/components/details_panel.py`

Displays contextual information for the currently selected timeline segment:

**Thread Level metrics:**
- Thread name, index, CPU core, duration
- Utilization percentage (`perf_thread_util`)
- Priority (`perf_thread_prio`)
- Migration count at timestamp
- Stack allocation and HWM at timestamp
- Heap allocation at timestamp

**System Wide metrics:**
- Per-core average load (iterates `range(NUM_CPUS)`)
- Total migrations for the thread
- Exec cycles and total cycles for the core

**Trace metadata:**
- Total duration, total events, thread count

<img width="1616" height="280" alt="image" src="https://github.com/user-attachments/assets/39e447a1-dfdc-4d6c-90d6-527dd4ccd41a" />


### 8.3 Signal Wiring

```python
# Segment click → Details Panel
_SectionView.segment_clicked → TimelineViewModel.segment_selected → DetailsPanel._on_segment_selected

# Range selection → Details Panel
_SectionView.selection_changed → TimelineViewModel.selection_changed → DetailsPanel._on_range_selected

# Viewport change → all sections repaint
TimelineViewModel.viewport_changed → all _SectionView instances
```

---

## 9. Event Table

**Source file:** `core/presentation/screens/components/events_grid.py`

### 9.1 Columns

| Column | Content |
|--------|---------|
| Timestamp | Relative seconds from trace start |
| Event Name | CTF event type (e.g., `thread_switched_in`) |
| Thread | Thread name or hex TID |
| CPU | Core ID |
| Details | Key-value pairs from the event args block |

### 9.2 Sorting and Filtering

- Default sort: chronological (ascending timestamp).
- Column-click sorting via `QSortFilterProxyModel`.
- Text filter box for event name or thread name substring matching.

### 9.3 Viewport Synchronization

When the user selects a range `[t0, t1]` on the timeline, the Events Grid filters to show
only events within that range. Clicking a row in the Events Grid scrolls the timeline to
that event's timestamp.

> **Note:** The Events Grid is disabled in Live Streaming Mode to avoid per-tick table
> overhead.
![Uploading image.png…]()


---

## 10. Viewport Synchronization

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

### 10.1 Zoom Controls

| Action | Keyboard / Mouse | Behavior |
|--------|-----------------|----------|
| Zoom In | `+` button or scroll up | Multiply range by `ZOOM_IN_FACTOR = 2.0` |
| Zoom Out | `-` button or scroll down | Multiply range by `ZOOM_OUT_FACTOR = 0.5` |
| Fit | `Fit` button | Reset viewport to full trace duration |
| Pan Left | `◄ Pan` button | Shift left by `PAN_FRACTION = 20%` of range |
| Pan Right | `Pan ►` button | Shift right by `PAN_FRACTION = 20%` of range |
| Jump to Start | `◄◄ Start` button | Set `t_start = 0` |
| Jump to End | `End ►►` button | Set `t_end = total_duration` |

### 10.2 Minimum Range

```python
MIN_RANGE_S = 1e-4   # 100 µs — minimum visible time range
```

Prevents zooming in beyond 100 µs, which would cause rendering artifacts.

---

## 11. Performance Optimizations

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

## 12. Configuration Reference

### 12.1 Visual Constants (dark_theme.py)

| Constant | Value | Description |
|----------|-------|-------------|
| `NUM_CPUS` | `3` | Number of CPU cores |
| `CPU_COLORS` | `['#58a6ff', '#3fb950', '#e3b341', '#f85149']` | Per-core lane colors |
| `ZOOM_IN_FACTOR` | `2.0` | Zoom in multiplier |
| `ZOOM_OUT_FACTOR` | `0.5` | Zoom out multiplier |
| `PAN_FRACTION` | `0.20` | Pan step as fraction of visible range |
| `MIN_RANGE_S` | `1e-4` | Minimum visible time range (100 µs) |

### 12.2 Layout Constants (timeline_canvas.py)

| Constant | Value | Description |
|----------|-------|-------------|
| `_SIDEBAR_W` | `155` | Frozen left panel width (px) |
| `_Y_SCALE` | `55.0` | Pixels per scene-unit |
| `_CPU_ROW_H` | `0.52` | Scene-units per CPU lane |
| `_CPU_LANE_PAD` | `0.08` | Scene-units of padding between lanes |
| `_LOAD_H_SU` | `2.5` | Load section height (scene-units) |
| `_FREQ_H_SU` | `0.7` | Freq section height (scene-units, placeholder) |
| `_SEL_H_SU` | `3.8` | Selection section height (scene-units) |

### 12.3 Thread State Constants (thread_state_canvas.py)

| Constant | Value | Description |
|----------|-------|-------------|
| `MAX_SLOTS` | `10` | Maximum visible thread state lanes |
| `LOD_THRESHOLD_S` | `0.100` | Detail Mode threshold (100 ms) |
| `LANE_H` | `16` | Lane height (px) |
| `LANE_GAP` | `2` | Gap between lanes (px) |
| `MIN_PX` | `0.5` | Pixel culling threshold |

---

## 13. Diagnostic Workflows

### 13.1 CPU Saturation

1. Open the **CPU Load Section**.
2. Look for sustained 100% load on all cores.
3. Use **Range Selection** to compute average load over the saturated window.
4. Check the **Top 4 threads** in the range summary to identify the dominant thread.

### 13.2 Scheduling Imbalance

1. Compare per-core load curves in the **CPU Load Section**.
2. If one core is at 100% while others are idle, the workload is not distributed.
3. Check thread migration count in the range summary.
4. Inspect the **CPU Core Lanes** to see which threads are pinned to which cores.

### 13.3 Scheduling Latency

1. Zoom into the **Thread State Timeline** to Detail Mode (< 100 ms window).
2. Find a thread that transitions from BLOCKED → READY but stays in READY for a long time.
3. The READY duration is the scheduling latency.
4. Use `ThreadStateMachine.ready_wait_time(tid)` to compute cumulative READY time.

### 13.4 Blocking / Wakeup Behavior

1. In the **Thread State Timeline**, find a BLOCKED segment.
2. Check the `cause` field in the `StateSegment` (e.g., `k_sleep_enter`, `mutex_lock_blocking`).
3. Find the corresponding wakeup event in the **Events Grid**.

### 13.5 Priority Inversion

1. Find a high-priority thread stuck in READY while a low-priority thread is RUNNING.
2. Check if the low-priority thread holds a mutex that the high-priority thread is waiting for.
3. The `cause` field on the high-priority thread's BLOCKED segment will show `mutex_lock_blocking`.

---

## 14. Troubleshooting

### 14.1 Thread Names Show as "Thread N"

**Symptom:** Thread blocks in the CPU Core Lanes show generic names like `Thread 5`.

**Cause:** The trace was captured without the CTF patch, so `perf_tid_map` events are
missing. Strategy 2 or 5 is being used, which assigns auto-generated names.

**Fix:** Apply the CTF patch and rebuild the firmware:
```bash
git -C $ZEPHYR_BASE apply zTracer/zephyr_patches/ztracer_ctf_changes.patch
west build -p always
```

### 14.2 Thread State Timeline Shows No Blocks

**Symptom:** Thread State Timeline lanes are empty even in Detail Mode.

**Cause:** The `ThreadStateMachine` did not process the trace file. This happens when the
`ThreadStateWorker` fails silently.

**Fix:** Check the application log for errors from `ThreadStateWorker`. Ensure the trace
file contains `thread_switched_in/out` and `thread_sched_ready` events.

### 14.3 Range Selection Does Not Work

**Symptom:** Clicking on the timeline does not start a range selection.

**Cause:** `flag_mode_active` is `True`. The toolbar "Flag Mode" button is active.

**Fix:** Click the "Flag Mode" button in the toolbar to deactivate it.

### 14.4 CPU Load Section Shows No Curves

**Symptom:** The CPU Load section is empty.

**Cause:** The trace does not contain `perf_cpu_load` events. This happens when the probe
is disabled or the sampling period is too long relative to the trace duration.

**Fix:** Ensure `CONFIG_ZTRACER_PROBE=y` in `prj.conf` and that the trace duration is at
least `CONFIG_ZTRACER_PROBE_MOD_PERIOD_MS` (default 2000 ms).
