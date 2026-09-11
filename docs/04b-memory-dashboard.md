<!-- SPDX-License-Identifier: Apache-2.0 -->

# 4b. Memory Dashboard — Technical Overview

---

## Table of Contents

1. [Overview](#1-overview)
2. [Component Hierarchy](#2-component-hierarchy)
3. [Quadrant A — Per-Thread Stack Usage](#3-quadrant-a--per-thread-stack-usage)
4. [Quadrant B — Per-Thread Heap Usage](#4-quadrant-b--per-thread-heap-usage)
5. [Quadrant C — Memory Slab Graph](#5-quadrant-c--memory-slab-graph)
6. [Quadrant D — Dynamic RAM Graph](#6-quadrant-d--dynamic-ram-graph)
7. [System Overview Panel](#7-system-overview-panel)
8. [Chart Widget — Shared Rendering Engine](#8-chart-widget--shared-rendering-engine)
9. [HeapReplayer — Domain Analytics](#9-heapreplayer--domain-analytics)
10. [Relationship with the Heap Profiler](#10-relationship-with-the-heap-profiler)
11. [Configuration Reference](#11-configuration-reference)
12. [Diagnostic Workflows](#12-diagnostic-workflows)
13. [Troubleshooting](#13-troubleshooting)

---

## 1. Overview

The Memory Dashboard is a 4-panel widget that provides a comprehensive view of memory
utilization across the entire Zephyr RTOS trace. It is a full port of the legacy
`memory_widget.py` with clean-architecture compatibility.

```
┌──────────────────────────┬──────────────────────────┐
│  A: Per-Thread Stack     │  B: Per-Thread Heap       │
│  [chart] [selector]      │  [chart] [selector]       │
├──────────────────────────┼──────────────────────────┤
│  C: Memory Slab          │  D: Dynamic RAM %         │
│  [chart] [vert legend]   │  [chart] [vert legend]    │
└──────────────────────────┴──────────────────────────┘
┌──────────────────────────────────────────────────────┐
│  System Overview (scrollable, bright text)           │
└──────────────────────────────────────────────────────┘
```

<img width="1916" height="1028" alt="image" src="https://github.com/user-attachments/assets/9cea4226-e90d-4a6e-9d95-f56be2803c1f" />


**Source file:** `core/presentation/screens/components/memory_dashboard.py`

---

## 2. Component Hierarchy

```
MainWindow
└── MemoryDashboard (QWidget)          [memory_dashboard.py]
    ├── Title Bar (QLabel)
    ├── QGridLayout (2×2)
    │   ├── [0,0] Quadrant A: Per-Thread Stack
    │   │   ├── _ChartWidget (stack usage lines)
    │   │   └── _StackThreadSelector (checkboxes + search)
    │   ├── [0,1] Quadrant B: Per-Thread Heap
    │   │   ├── _ChartWidget (heap outstanding bytes)
    │   │   └── _StackThreadSelector (checkboxes + search)
    │   ├── [1,0] Quadrant C: Memory Slab
    │   │   ├── _ChartWidget (used/free/max blocks)
    │   │   └── _VertLegend (scrollable color legend)
    │   └── [1,1] Quadrant D: Dynamic RAM %
    │       ├── _ChartWidget (heap+slab combined)
    │       └── _VertLegend
    └── System Overview Panel (QScrollArea)
        └── Bright-text metric cards
```

**Key source files:**

| File | Layer | Responsibility |
|------|-------|----------------|
| `presentation/screens/components/memory_dashboard.py` | Presentation | All 4 quadrants + System Overview |
| `domain/models/trace.py` | Domain | All memory event accessors |
| `domain/analytics/heap_replayer.py` | Domain | Per-thread heap timeline reconstruction |

---

## 3. Quadrant A — Per-Thread Stack Usage

### 3.1 Purpose

Tracks the stack runtime usage for each thread over time. Enables identification
of threads approaching their allocated stack size, which can cause stack overflow and
silent memory corruption.

<img width="959" height="316" alt="image" src="https://github.com/user-attachments/assets/643de624-2690-458b-8544-1ae97ba12e1a" />


### 3.2 Data Sources

```python
# core/domain/models/trace.py
@property
def thread_stack_events(self) -> List[tuple]:
    return self.events.get('perf_thread_stack', [])
    # Each event: (ts: float, thread_idx: int, stack_used_bytes: int)

@property
def thread_stack_alloc_events(self) -> List[tuple]:
    return (
        self.events.get('perf_stack_alloc', [])
        or self.events.get('perf_thread_stack_alloc', [])
        or self.events.get('perf_thread_stack_a', [])
    )
    # Each event: (ts: float, thread_idx: int, stack_allocated_bytes: int)
```

**Backward compatibility:** `thread_stack_alloc_events` tries three event name variants
to support different firmware versions. Do not remove any variant.

### 3.3 Derived Metrics

```python
# core/domain/models/trace.py
def thread_latest_stack(self, thread_idx: int) -> Optional[int]:
    """Most recent stack HWM for thread_idx."""
    vals = [s for ts, tidx, s in self.thread_stack_events if tidx == thread_idx]
    return vals[-1] if vals else None

def thread_stack_at_ts(self, thread_idx: int, ts: float) -> Optional[int]:
    """Stack HWM for thread_idx at or before timestamp ts."""
    vals = [(t, s) for t, tidx, s in self.thread_stack_events
            if tidx == thread_idx and t <= ts + 0.001]
    return vals[-1][1] if vals else None
```

### 3.4 UI Components

**`_StackThreadSelector`:**
- Fixed width: 190 px.
- Scrollable list of checkboxes, one per thread.
- Each row: checkbox + color swatch + thread name + peak HWM bytes.
- `set_filter(text)`: Hides rows whose thread name does not contain the search string.
- `selected_ids()`: Returns the set of checked thread indices.

**Top-N Filter:**
```python
self._stack_top_combo.addItems(['Top 5', 'Top 10', 'Top 15', 'All'])
```
Limits the chart to the N threads with the highest peak stack usage.

### 3.5 Stack Pressure Analysis

- **Overflow risk:** If `thread_latest_stack(tid)` approaches `thread_latest_stack_alloc(tid)`,
  the thread is at risk of stack overflow.
- **Trend analysis:** A rising stack HWM over time indicates a thread is using progressively
  deeper call stacks (e.g., recursive algorithms or growing interrupt nesting).

---

## 4. Quadrant B — Per-Thread Heap Usage

### 4.1 Purpose

Tracks the outstanding heap allocation bytes per thread over time. Enables identification
of threads that are growing their heap footprint without freeing memory (potential leaks).

<img width="928" height="328" alt="image" src="https://github.com/user-attachments/assets/775209e2-03cd-43fa-ae09-2c8d7ea75c40" />


### 4.2 Data Sources

```python
# core/domain/models/trace.py
@property
def thread_heap_alloc_events(self) -> List[tuple]:
    return self.events.get('perf_heap_tid_alloc', [])
    # Each event: (ts: float, thread_idx: int, bytes_allocated: int)

@property
def thread_heap_free_events(self) -> List[tuple]:
    return self.events.get('perf_heap_tid_free', [])
    # Each event: (ts: float, thread_idx: int, bytes_freed: int)

@property
def thread_heap_peak(self) -> dict:
    return self.events.get('_thread_heap_peak', {})
    # {tid: peak_bytes} — pre-computed by the parser
```

### 4.3 Per-Thread Heap Timeline Reconstruction

The `HeapReplayer` domain analytics class reconstructs the outstanding allocation timeline:

```python
# core/domain/analytics/heap_replayer.py
class HeapReplayer:
    @staticmethod
    def build_timeline(alloc_events, tid=None) -> List[Tuple[float, int]]:
        """
        Replay alloc/free events to produce (ts, outstanding_bytes) timeline.
        tid=None → aggregate across all threads.
        """
```

**Algorithm:**
1. Merge `perf_heap_tid_alloc` and `perf_heap_tid_free` events, sorted by timestamp.
2. Maintain a running `current_bytes` counter.
3. On alloc: `current_bytes += size`.
4. On free: `current_bytes = max(0, current_bytes - size)` (never goes negative).
5. Track `peak_bytes` as the maximum `current_bytes` seen.
6. Emit `(ts, current_bytes)` at each event.

### 4.4 Thread Attribution

```python
# core/domain/models/trace.py
def thread_heap_peak_by_idx(self, thread_idx: int) -> Optional[int]:
    """Peak heap bytes for thread_idx, using TID→index mapping."""
    idx_to_tid = {v: k for k, v in self._build_tid_to_idx().items()}
    tid = idx_to_tid.get(thread_idx)
    return self.thread_heap_peak.get(tid) if tid is not None else None
```

### 4.5 Heap Growth Patterns

| Pattern | Interpretation |
|---------|----------------|
| Monotonically increasing | Memory leak — allocations without corresponding frees |
| Sudden spike | Large allocation (e.g., image buffer, audio frame) |
| Sawtooth | Normal alloc/free cycles |
| Flat line | Thread not allocating heap memory |

---

## 5. Quadrant C — Memory Slab Graph

### 5.1 Purpose

Tracks the Zephyr kernel slab allocator utilization. Slabs are fixed-size memory pools
used for kernel objects (semaphores, mutexes, message queues, etc.). Exhaustion causes
allocation failures.

<img width="956" height="310" alt="image" src="https://github.com/user-attachments/assets/f7464fb8-cf8b-4219-aed7-c6acbb39e6f6" />


### 5.2 Data Sources

```python
# core/domain/models/trace.py
@property
def slab_used_events(self) -> List[tuple]:
    return self.events.get('perf_slab_used', [])
    # Each event: (ts: float, used_blocks: int)

@property
def slab_free_events(self) -> List[tuple]:
    return self.events.get('perf_slab_free', [])
    # Each event: (ts: float, free_blocks: int)

@property
def slab_max_events(self) -> List[tuple]:
    return self.events.get('perf_slab_max', [])
    # Each event: (ts: float, max_blocks: int)
```

### 5.3 Chart Series

| Series | Color | Event Source | Meaning |
|--------|-------|--------------|---------|
| Used blocks | `#bc8cff` (purple) | `perf_slab_used` | Currently allocated slab blocks |
| Free blocks | `#3fb950` (green) | `perf_slab_free` | Available slab blocks |
| Max blocks | `#f85149` (red) | `perf_slab_max` | Total slab capacity |

### 5.4 Slab Exhaustion Analysis

- **Used blocks approaching Max blocks** → slab exhaustion risk.
- **Free blocks reaching 0** → next slab allocation will fail.
- **Sudden drop in Free blocks** → burst of kernel object creation.

### 5.5 Default Block Size Assumption

```python
_SLAB_BLK_SZ = 64   # bytes — assumed default slab block size for byte conversion
```

This is a display-only constant used for approximate byte conversion in tooltips.

---

## 6. Quadrant D — Dynamic RAM Graph

### 6.1 Purpose

Tracks the combined dynamic memory utilization (Heap + Slab) as a percentage of total
physical RAM. Provides a single high-level view of overall memory pressure.

<img width="938" height="330" alt="image" src="https://github.com/user-attachments/assets/2ccf2985-7140-478a-a133-a35c9742d550" />


### 6.2 Data Sources

```python
# core/domain/models/trace.py
@property
def heap_alloc_events(self) -> List[tuple]:
    return self.events.get('perf_heap_alloc', [])
    # Each event: (ts: float, seq: int, bytes_allocated: int)

@property
def ram_used_events(self) -> List[tuple]:
    return self.events.get('perf_ram_used', [])
    # Each event: (ts: float, bytes_used: int)

@property
def phys_ram_events(self) -> List[tuple]:
    return self.events.get('perf_phys_ram', [])
    # Each event: (ts: float, used_bytes: int, free_bytes: int)
```

### 6.3 Physical RAM Accessors

```python
# core/domain/models/trace.py
@property
def phys_ram_used(self) -> Optional[int]:
    ev = self.phys_ram_events
    return ev[-1][1] if ev else None

@property
def phys_ram_free(self) -> Optional[int]:
    ev = self.phys_ram_events
    return ev[-1][2] if ev else None

@property
def phys_ram_total(self) -> Optional[int]:
    used = self.phys_ram_used
    free = self.phys_ram_free
    if used is not None and free is not None:
        return used + free
    return None
```

**Invariant:** `phys_ram_total = phys_ram_used + phys_ram_free`. Do not compute total
independently.

### 6.4 Chart Series

| Series | Color | Meaning |
|--------|-------|---------|
| Dynamic used | `#58a6ff` (blue) | Heap + Slab combined usage |
| Dynamic available | `#3fb950` (green) | Remaining free dynamic memory |

---

## 7. System Overview Panel

### 7.1 Purpose

A scrollable panel at the bottom of the Memory Dashboard that displays high-density
system-level memory metrics in bright, readable text.

<img width="707" height="271" alt="image" src="https://github.com/user-attachments/assets/a4880bd5-a254-4998-97bc-4b4e748531fb" />


### 7.2 Metrics Displayed

| Metric | Source | Description |
|--------|--------|-------------|
| Physical RAM used | `phys_ram_used` | Last reported physical RAM usage |
| Physical RAM free | `phys_ram_free` | Last reported physical RAM free |
| Physical RAM total | `phys_ram_total` | `used + free` |
| ROM binary size | `rom_binary_size` | From `perf_rom_image` or `perf_rom_used` |
| ROM total | `rom_total` | From `perf_rom_image`, `perf_rom_phys`, or `perf_rom_used` |
| ROM free | `rom_free` | `rom_total - rom_binary_size` |
| XIP build | `is_xip_build` | `True` if `perf_rom_used` events present |
| MMU enabled | `mmu_enabled` | From `perf_mmu_status` |
| MMU page size | `mmu_page_size` | From `perf_mmu_status` (default: 4096) |
| HW stack protection | `hw_stack_protection` | From `perf_guard_band_size` |
| Guard band total | `guard_band_total` | `guard_band_count × guard_band_size` |
| VAS size | `vas_size` | Virtual address space size |
| PAS size | `pas_size` | Physical address space size |
| Demand paging enabled | `demand_paging_enabled` | From `perf_page_faults` |
| Total page faults | `total_page_faults` | From `perf_page_faults` |
| Free page frames | `free_page_frames` | From `perf_page_frames` |
| Total page frames | `total_page_frames` | From `perf_page_frames` |

### 7.3 ROM / Flash Accessors

```python
# core/domain/models/trace.py
@property
def rom_image_events(self) -> List[tuple]:
    return self.events.get('perf_rom_image', [])

@property
def rom_phys_events(self) -> List[tuple]:
    return self.events.get('perf_rom_phys', [])

@property
def is_xip_build(self) -> bool:
    return bool(self.rom_used_events)
```

### 7.4 MMU / Hardware Protection Accessors

```python
# core/domain/models/trace.py
@property
def mmu_enabled(self) -> bool:
    ev = self.mmu_status_events
    return bool(ev[-1][1]) if ev else False

@property
def mmu_page_size(self) -> int:
    ev = self.mmu_status_events
    return ev[-1][2] if ev else 4096

@property
def hw_stack_protection(self) -> bool:
    ev = self.guard_band_events
    return bool(ev[-1][1]) if ev else False

@property
def guard_band_total(self) -> int:
    ev = self.guard_band_events
    if ev and ev[-1][1] > 0:
        return ev[-1][1] * ev[-1][2]
    return 0
```

---

## 8. Chart Widget — Shared Rendering Engine

### 8.1 `_ChartWidget`

All four quadrant charts use the same `_ChartWidget` class:

```python
class _ChartWidget(QWidget):
    _PL, _PR, _PT, _PB = 62, 12, 24, 30   # Left, Right, Top, Bottom padding (px)
```

**Critical invariant:** `_PL = 62` — the Y-axis label width and chart area are coupled.
If you change `_PL`, you must also adjust the Y-axis label rendering.

### 8.2 Rendering Pipeline

```
set_data(series, t_end)
    ↓ Compute y_max = max(all values) × 1.15   (15% headroom)
    ↓ paintEvent()
        ↓ Fill background (BG_DARK)
        ↓ Draw grid lines (5 horizontal, at 0%, 25%, 50%, 75%, 100% of y_max)
        ↓ Draw Y-axis labels (left of chart area)
        ↓ Draw X-axis time labels (bottom of chart area)
        ↓ Draw title (gold, bold, top-left)
        ↓ For each series: draw QPolygonF polyline
        ↓ Draw chart border
        ↓ If hover: draw crosshair + tooltip
```

### 8.3 Hover Tooltip

```python
def _draw_tooltip(self, p, mx, my, PL, PT, cw, ch, H, t_hover, entries, fm):
```

- Vertical dashed line at hover X position.
- Horizontal dotted line at hover Y position.
- Tooltip box (white background, dark text) showing:
  - `t = <timestamp>`
  - For each series: `<series_name>: <value>` with color swatch.
- Maximum 8 series shown; truncated with `... +N more` if exceeded.

### 8.4 Interpolation

```python
def _interpolate(pts: list, t: float) -> Optional[float]:
    """Linear interpolation between the two nearest data points."""
```

Used to compute the exact value at the hover position even when the hover timestamp falls
between two recorded events.

### 8.5 `_VertLegend`

Used in Quadrant C and D for a scrollable vertical color legend:
- Fixed width: 148 px.
- Each row: 10×10 px color swatch + label text.
- Scrollable via `QScrollArea` when the number of series exceeds the visible height.

### 8.6 `_StackedBarWidget`

Used in the System Overview panel for proportional memory map visualization:
- Horizontal stacked bar showing relative sizes of memory regions.
- Each segment: `(color, label, size_bytes)`.
- Labels drawn inside segments if the segment is wider than 38 px.

---

## 9. HeapReplayer — Domain Analytics

**Source file:** `core/domain/analytics/heap_replayer.py`

### 9.1 API

```python
class HeapReplayer:
    @staticmethod
    def build_timeline(
        alloc_events: List[tuple],
        tid: Optional[int] = None
    ) -> List[Tuple[float, int]]:
        """
        Replay alloc/free events to produce (ts, outstanding_bytes) timeline.

        Parameters:
            alloc_events: Combined list of (ts, tid, bytes, 'alloc'|'free') tuples.
            tid: If specified, filter to this thread index only.
                 If None, aggregate across all threads.

        Returns:
            List of (timestamp, outstanding_bytes) pairs, sorted by timestamp.

        Invariant: outstanding_bytes is never negative.
        """
```

### 9.2 Algorithm Detail

```python
current_bytes = 0
peak_bytes    = 0
timeline      = []

for ts, event_tid, size, event_type in sorted(events, key=lambda e: e[0]):
    if tid is not None and event_tid != tid:
        continue
    if event_type == 'alloc':
        current_bytes += size
    else:  # 'free'
        current_bytes = max(0, current_bytes - size)
    peak_bytes = max(peak_bytes, current_bytes)
    timeline.append((ts, current_bytes))

return timeline
```

**Why `max(0, current_bytes - size)`?** Free events can arrive for allocations that
occurred before the trace started. Without this guard, `current_bytes` would go negative,
corrupting the chart.

### 9.3 Usage in Memory Dashboard

```python
# memory_dashboard.py
def _refresh_heap_chart(self):
    for tidx in self._heap_selector.selected_ids():
        timeline = HeapReplayer.build_timeline(
            self._trace_data.thread_heap_alloc_events +
            self._trace_data.thread_heap_free_events,
            tid=tidx
        )
        series.append((thread_name, timeline, thread_color(tidx)))
    self._heap_chart.set_data(series, self._trace_data.total_duration)
```

---

## 10. Relationship with the Heap Profiler

The Memory Dashboard and the Heap Profiler are complementary views of the same underlying
heap allocation data:

| Aspect | Memory Dashboard | Heap Profiler |
|--------|-----------------|---------------|
| **Granularity** | Aggregate timelines (bytes over time) | Individual allocation records |
| **Thread attribution** | Per-thread outstanding bytes | Per-allocation thread + call stack |
| **Leak detection** | Visual trend (monotonically growing curve) | Explicit leak report (unfreed allocations) |
| **Call stack** | Not shown | Full call stack per allocation |
| **Symbol resolution** | Not required | Requires `zephyr.elf` + `addr2line` |
| **Data source** | `perf_heap_tid_alloc`, `perf_heap_tid_free` | `_alloc_callstacks`, `perf_heap_alloc` |
| **Use case** | "Which thread is growing?" | "Which call path is allocating?" |

**Recommended workflow:**
1. Use the Memory Dashboard to identify a thread with growing heap usage.
2. Switch to the Heap Profiler → Tab 1 to filter allocations by that thread.
3. Use the Allocation Flamegraph (Tab 2) to find the call path responsible.

---

## 11. Configuration Reference

### 11.1 Color Constants (memory_dashboard.py)

| Constant | Value | Description |
|----------|-------|-------------|
| `HEAP_ALLOC_COLOR` | `#58a6ff` | Blue — heap allocated |
| `HEAP_FREE_COLOR` | `#3fb950` | Green — heap free |
| `HEAP_HWM_COLOR` | `#f85149` | Red — heap high-watermark |
| `SLAB_USED_COLOR` | `#bc8cff` | Purple — slab used |
| `SLAB_FREE_COLOR` | `#3fb950` | Green — slab free |
| `STACK_TOTAL_COLOR` | `#e3b341` | Yellow — stack total |
| `PHYS_USED_COLOR` | `#58a6ff` | Blue — physical RAM used |
| `PHYS_FREE_COLOR` | `#3fb950` | Green — physical RAM free |
| `ROM_USED_COLOR` | `#f0883e` | Orange — ROM used |
| `DYN_USED_COLOR` | `#58a6ff` | Blue — dynamic used |
| `DYN_AVAIL_COLOR` | `#3fb950` | Green — dynamic available |

### 11.2 Chart Widget Constants

| Constant | Value | Description |
|----------|-------|-------------|
| `_PL` | `62` | Left padding (Y-axis label width) |
| `_PR` | `12` | Right padding |
| `_PT` | `24` | Top padding |
| `_PB` | `30` | Bottom padding (X-axis label height) |
| `_SLAB_BLK_SZ` | `64` | Assumed slab block size for byte conversion |

### 11.3 Probe Events Required

| Quadrant | Required Events | Probe Config |
|----------|----------------|--------------|
| A (Stack) | `perf_thread_stack`, `perf_stack_alloc` | `CONFIG_THREAD_STACK_INFO=y` |
| B (Heap) | `perf_heap_tid_alloc`, `perf_heap_tid_free` | `CONFIG_ZTRACER_PROBE=y` |
| C (Slab) | `perf_slab_used`, `perf_slab_free`, `perf_slab_max` | `CONFIG_ZTRACER_PROBE=y` |
| D (RAM) | `perf_heap_alloc`, `perf_phys_ram` | `CONFIG_ZTRACER_PROBE=y` |
| System Overview | `perf_phys_ram`, `perf_rom_*`, `perf_mmu_status`, `perf_guard_band_size`, `perf_vas_pas`, `perf_page_*` | `CONFIG_ZTRACER_PROBE=y` |

---

## 12. Diagnostic Workflows

### 12.1 Stack Overflow Risk

1. Open **Quadrant A (Per-Thread Stack)**.
2. Enable all threads in the selector.
3. Find threads where the stack usage line is close to the allocated size.
4. Use `thread_stack_at_ts(tid, ts)` to check stack usage at a specific moment.
5. If `hw_stack_protection = True` (System Overview), a guard band violation would have
   triggered a fault.

### 12.2 Thread-Attributed Memory Leak

1. Open **Quadrant B (Per-Thread Heap)**.
2. Look for a thread whose outstanding bytes grow monotonically without decreasing.
3. Note the thread name and switch to the Heap Profiler for call-stack analysis.

### 12.3 Slab Exhaustion

1. Open **Quadrant C (Memory Slab)**.
2. Look for the Used blocks line approaching the Max blocks line.
3. If Free blocks reaches 0, the next kernel object allocation will fail.
4. Correlate with the CPU Dashboard to find which threads were active during the burst.

### 12.4 Overall Memory Pressure

1. Open **Quadrant D (Dynamic RAM)**.
2. Look for the Dynamic used line approaching the total physical RAM.
3. Check the System Overview panel for exact physical RAM numbers.

### 12.5 XIP / ROM Analysis

1. Open the **System Overview** panel.
2. Check `ROM binary size` vs `ROM total` to see flash utilization.
3. `is_xip_build = True` means the firmware executes directly from flash (XIP).
4. `ROM free` shows remaining flash capacity for future firmware growth.

### 12.6 Demand Paging Analysis

1. Open the **System Overview** panel.
2. Check `demand_paging_enabled` — if `True`, the system uses demand paging.
3. `total_page_faults` shows how many times a page was not in RAM and had to be loaded.
4. High page fault counts indicate memory pressure causing frequent page evictions.

---

## 13. Troubleshooting

### 13.1 Quadrant A Shows No Stack Data

**Symptom:** Per-Thread Stack chart is empty.

**Cause:** The trace does not contain `perf_thread_stack` events.

**Fix:** Ensure `CONFIG_THREAD_STACK_INFO=y` and `CONFIG_ZTRACER_PROBE=y` in `prj.conf`.
The probe must run for at least one sampling period (default 2000 ms).

### 13.2 Quadrant B Shows No Heap Data

**Symptom:** Per-Thread Heap chart is empty.

**Cause:** The trace does not contain `perf_heap_tid_alloc` events.

**Fix:** Ensure `CONFIG_ZTRACER_PROBE=y` and `CONFIG_HEAP_MEM_POOL_SIZE > 0` in `prj.conf`.

### 13.3 System Overview Shows "N/A" for All Metrics

**Symptom:** All System Overview metrics show "N/A".

**Cause:** The trace does not contain `perf_phys_ram`, `perf_rom_*`, or `perf_mmu_status`
events.

**Fix:** Ensure `CONFIG_ZTRACER_PROBE=y` in `prj.conf`. These events are emitted by the
probe's periodic sampling loop.

### 13.4 Heap Outstanding Bytes Goes Negative

**Symptom:** Quadrant B shows negative values.

**Cause:** This should not happen — `HeapReplayer` uses `max(0, current_bytes - size)`.
If it occurs, it indicates a bug in the `HeapReplayer` implementation.

**Fix:** Check `heap_replayer.py` for the `max(0, ...)` guard in the free event handler.

### 13.5 Stack Allocation Size Not Shown

**Symptom:** The stack allocation line (showing the allocated size) is missing from
Quadrant A.

**Cause:** The firmware uses a different event name for stack allocation. The accessor
tries three variants: `perf_stack_alloc`, `perf_thread_stack_alloc`, `perf_thread_stack_a`.

**Fix:** Check which event name the firmware emits and add it as a fourth variant in
`thread_stack_alloc_events` in `trace.py`.
