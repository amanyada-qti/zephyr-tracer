<!-- SPDX-License-Identifier: Apache-2.0 -->

# 4c. Heap Profiler — Technical Overview

---

## Table of Contents

1. [Overview](#1-overview)
2. [Component Hierarchy](#2-component-hierarchy)
3. [Symbol Resolution Engine](#3-symbol-resolution-engine)
4. [Tab 1 — Heap Allocations](#4-tab-1--heap-allocations)
5. [Tab 2 — Allocation Flamegraph](#5-tab-2--allocation-flamegraph)
6. [Tab 3 — Thread Profiling and CPU Flamegraph](#6-tab-3--thread-profiling-and-cpu-flamegraph)
7. [ExecutionProfiler — Domain Analytics](#7-executionprofiler--domain-analytics)
8. [Configuration Reference](#8-configuration-reference)
9. [Diagnostic Workflows](#9-diagnostic-workflows)
10. [Troubleshooting](#10-troubleshooting)

---

## 1. Overview

The Heap Profiler is a three-tab advanced debugging window that provides:

- **Tab 1 — Heap Allocations:** Individual allocation records with call stacks and leak detection.
- **Tab 2 — Allocation Flamegraph:** Call-path tree weighted by bytes allocated.
- **Tab 3 — Thread Profiling / CPU Flamegraph:** Hot functions and CPU execution flamegraph.

**Source file:** `core/presentation/screens/components/heap_profiler.py` (1874 lines)

**Key improvement over legacy:** Asynchronous symbol resolution via `SymbolResolverWorker`
on a background `QThread`. The legacy implementation blocked the UI for every `addr2line`
call.

---

## 2. Component Hierarchy

```
HeapProfilerWindow (QWidget)           [heap_profiler.py]
├── QTabWidget
│   ├── Tab 1: Heap Allocations
│   │   ├── QSplitter (vertical)
│   │   │   ├── Top: Allocation Table
│   │   │   │   ├── _AllocTableModel (QAbstractTableModel)
│   │   │   │   ├── QSortFilterProxyModel
│   │   │   │   └── QTableView
│   │   │   └── Bottom: QSplitter (horizontal)
│   │   │       ├── Call Stack Panel (QTextEdit)
│   │   │       └── Leak Report Panel (QTextEdit)
│   │   └── Controls: thread filter, size filter, "Resolve Symbols" button
│   ├── Tab 2: Allocation Flamegraph
│   │   ├── _FlamegraphWidget (cpu_mode=False)
│   │   └── Call-Path Table
│   │       ├── _CallPathTableModel (QAbstractTableModel)
│   │       └── QTableView
│   └── Tab 3: Thread Profiling
│       ├── Hot Functions Table
│       │   ├── QAbstractTableModel (inline)
│       │   └── QTableView
│       └── CPU Flamegraph
│           └── _FlamegraphWidget (cpu_mode=True)
└── Status bar (progress label)

Background Workers:
├── SymbolResolverWorker (QThread)     [infrastructure/workers/symbol_resolver_worker.py]
└── _ElfResolver (synchronous cache)  [heap_profiler.py]
```

**Key source files:**

| File | Layer | Responsibility |
|------|-------|----------------|
| `presentation/screens/components/heap_profiler.py` | Presentation | All 3 tabs, flamegraph, table models |
| `infrastructure/workers/symbol_resolver_worker.py` | Infrastructure | Async batch symbol resolution |
| `infrastructure/symbol_resolver/pyelf_adapter.py` | Infrastructure | ELF file parsing adapter |
| `domain/models/trace.py` | Domain | `alloc_callstacks`, `thread_callstack_events` |
| `domain/analytics/execution_profiler.py` | Domain | Hot functions, call-stack samples |

---

## 3. Symbol Resolution Engine

### 3.1 `_ElfResolver` (Synchronous Cache)

```python
class _ElfResolver:
    def __init__(self, elf_path: str = ''):
        self._elf   = elf_path
        self._cache: Dict[int, str] = {}
```

**Resolution algorithm (`resolve(pc: int) -> str`):**
1. Check `self._cache[pc]` — return immediately if cached.
2. If no ELF path or file not found — return `f'0x{pc:08x}'`.
3. Execute: `addr2line -e <elf> -f -C -i 0x<pc>`
   - `-f`: Print function names.
   - `-C`: Demangle C++ names.
   - `-i`: Expand inline functions (critical for accurate attribution).
4. Parse output: pairs of `(function_name, file:line)`.
5. **Inline expansion logic:** With `-i`, `addr2line` returns all inlined frames.
   - Use the **outermost** function (last pair) as the primary name.
   - If multiple frames: append `[via <innermost_func>]` to show the inline chain.
6. Cache and return the result.

**Why `-i` matters:** Without `-i`, `addr2line` reports the innermost inlined function
(e.g., `k_current_get`) instead of the real outer function (e.g., `z_thread_entry`).
This is mandatory for correct attribution.

### 3.2 Asynchronous Batch Resolution

```python
# infrastructure/workers/symbol_resolver_worker.py
class SymbolResolverWorker(QThread):
    finished = Signal(dict)   # {pc: resolved_string}
    progress = Signal(int)    # 0–100
```

**Workflow:**
1. `HeapProfilerWindow` collects all unique PCs from all `AllocRecord.frames`.
2. `SymbolResolverWorker` is started on a background `QThread`.
3. Worker calls `_ElfResolver.resolve(pc)` for each unique PC.
4. Emits `progress` signal periodically.
5. On completion, emits `finished(batch_result)`.
6. Main thread calls `_ElfResolver.populate_cache(batch_result)` and refreshes all tables.

**Performance benefit:** The main Qt event loop is never blocked. A progress label shows
"Resolving symbols…" while the worker runs.

### 3.3 Pre-Resolved Symbols in `AllocRecord`

```python
class AllocRecord:
    __slots__ = ('seq', 'ts', 'tid', 'tid_name', 'size', 'frames',
                 'leaked', 'resolved_frames')
    resolved_frames: List[str] = []   # Populated after async resolution
```

`_AllocTableModel.data()` uses `rec.resolved_frames[0]` if available, avoiding any
resolver call during table rendering or scrolling.

---

## 4. Tab 1 — Heap Allocations

### 4.1 Allocation Record Model

```python
class AllocRecord:
    seq:             int        # Sequential allocation number
    ts:              float      # Timestamp (relative seconds)
    tid:             int        # Thread ID (raw 32-bit)
    tid_name:        str        # Thread name
    size:            int        # Allocation size in bytes
    frames:          List[int]  # Call stack PCs (Frame 0 = allocation site)
    leaked:          bool       # True if no corresponding free found
    resolved_frames: List[str]  # Pre-resolved symbol strings (populated async)
```

**Data Source:** `TraceData.alloc_callstacks` (`_alloc_callstacks` event key):
```python
# core/domain/models/trace.py
@property
def alloc_callstacks(self) -> dict:
    return self.events.get('_alloc_callstacks', {})
    # {seq: {'ts': float, 'tid': int, 'size': int, 'frames': [pc0, pc1, ...]}}
```


### 4.2 Heap Allocation Table

<img width="1095" height="852" alt="image" src="https://github.com/user-attachments/assets/5fe6599e-d3a1-4338-9375-f2b3fe49f209" />

**Model:** `_AllocTableModel(QAbstractTableModel)`

| Column | Index | Content | Sort Key |
|--------|-------|---------|----------|
| `#` | 0 | Sequential allocation number | `rec.seq` |
| `Time` | 1 | `fmt_time(rec.ts)` | `rec.ts` |
| `Thread` | 2 | `rec.tid_name` (colored by thread) | `rec.tid_name` |
| `Size` | 3 | `_fmt_bytes(rec.size)` | `rec.size` |
| `Frame 0 (caller)` | 4 | Pre-resolved symbol or `0x<pc>` | — |
| `Leaked` | 5 | `⚠ LEAKED` (red) or empty | `1 if leaked else 0` |

**Sorting:** Via `QSortFilterProxyModel` with custom `_SORT_ROLE = Qt.UserRole + 10`.

**Filtering:**
- Thread filter: combo box to select a specific thread or "All threads".
- Size filter: minimum allocation size threshold.
- Leaked-only filter: checkbox to show only leaked allocations.

### 4.3 Call Stack Panel

<img width="781" height="833" alt="image" src="https://github.com/user-attachments/assets/bc7b74f5-c3bd-4d73-a1e3-d780efee45f3" />


A `QTextEdit` (read-only) that displays the full resolved call stack for the selected
allocation:

```
Frame 0: <function_name>  (<file>:<line>)   ← allocation site
Frame 1: <caller>
Frame 2: <caller's caller>
...
Frame N: <thread entry point>
```

### 4.4 Leak Report

<img width="785" height="665" alt="image" src="https://github.com/user-attachments/assets/c36b0c0e-05df-4d0f-812a-400405dd182f" />

A `QTextEdit` (read-only) that displays a summary of all leaked allocations.

**Leak definition:** An `AllocRecord` with `leaked = True` — an allocation for which no
corresponding free event was found in the trace.

**Report format:**
```
Total leaked: <N> allocations, <total_bytes>

Top leaked call paths (by bytes):
  <bytes>  <count>  <Frame 0 symbol>
  ...
```

**Leak detection algorithm:**
1. Build a set of freed sequence numbers from `perf_heap_free` events.
2. For each `AllocRecord`, set `leaked = True` if its `seq` is not in the freed set.
3. Group leaked records by `Frame 0` PC for ranking.

---

## 5. Tab 2 — Allocation Flamegraph

### 5.1 Flamegraph Node Model
<img width="1893" height="468" alt="image" src="https://github.com/user-attachments/assets/dba88e65-92af-4c83-83b3-b60a2ffaba55" />


```python
class _FlameNode:
    __slots__ = ('pc', 'name', 'total_bytes', 'count', 'children', 'parent')

    pc:          int                     # Program counter (0 for root)
    name:        str                     # Resolved function name
    total_bytes: int                     # Total bytes allocated through this node
    count:       int                     # Number of allocations through this node
    children:    Dict[int, '_FlameNode'] # {pc: child_node}
    parent:      Optional['_FlameNode']  # Parent node (None for root)
```

**Tree structure:**
```
root ('All Allocations')
└── z_thread_entry          ← outermost caller (Frame N)
    └── cam_encoder_fn
        └── encode_slice
            └── k_malloc    ← allocation site (Frame 0)
```

Frames are stored in **reversed order** so the outermost caller is closest to the root
and the allocation site is the leaf.

### 5.2 Call-Path Tree Construction

<img width="1900" height="290" alt="image" src="https://github.com/user-attachments/assets/651bc499-f5b7-4ddc-8303-a836677bab89" />

```python
def _build_flame_tree(records: List[AllocRecord],
                      resolver: Optional[_ElfResolver]) -> _FlameNode:
```

**Algorithm:**
1. Create root node `_FlameNode(0, 'All Allocations')`.
2. For each `AllocRecord`:
   a. Add `rec.size` to `root.total_bytes`; increment `root.count`.
   b. Filter out zero PCs: `frames = [f for f in rec.frames if f != 0]`.
   c. Reverse frames: outermost caller first → allocation site last.
   d. Walk the tree, creating child nodes as needed.
   e. At each node: `node.total_bytes += rec.size`; `node.count += 1`.
3. Return root.

**Complexity:** O(N × D) where N = number of allocations, D = call stack depth.

### 5.3 Layout Algorithm

```python
def _layout_node(self, node: _FlameNode,
                 x0: float, x1: float, depth: int) -> None:
```

**Algorithm (recursive, proportional width):**
1. Append `(x0, x1, depth, node)` to `self._layout`.
2. Sort children by `total_bytes` descending (largest child leftmost).
3. For each child:
   - `w = (x1 - x0) × child.total_bytes / node.total_bytes`
   - Skip if `w < 4e-4` (narrower than 0.04% of total — culling threshold).
   - Recurse: `_layout_node(child, x, x + w, depth + 1)`.

**Coordinate system:**
- X: `[0.0, 1.0]` normalized fraction of total bytes.
- Y: depth level (0 = root at bottom, max_depth = leaves at top).

### 5.4 Rendering

```python
def paintEvent(self, _) -> None:
```

**Rendering pipeline:**
1. Fill background (`BG_DARK`).
2. If `self._layout` is empty → draw empty-state message.
3. Compute chart dimensions: `W, H, cw, ch, rh = self._chart_dims()`.
4. For each `(x0, x1, depth, node)` in `self._layout`:
   a. Compute pixel rect: `px0, py, pw, ph = self._px_rect(x0, x1, depth, cw, ch, rh)`.
   b. Fill rect with `_node_color(node)`.
   c. If node is hovered: overlay `QColor(255, 255, 255, 55)` highlight.
   d. Draw 1px dark border.
   e. If `pw >= 24`: draw truncated function name label.
5. Draw bottom status bar: total bytes/samples + zoom hint.

**Row height calculation:**
```python
n_rows = max(self._max_depth + 1, 1)
rh = max(16, ch // n_rows)   # Minimum 16 px per row
```

**Y-coordinate mapping (root at bottom):**
```python
py = self._PT + ch - (depth + 1) * rh
```

### 5.5 Interaction — Zoom and Selection

| Interaction | Action |
|-------------|--------|
| Left-click on node with children | Zoom into subtree (`_view_root = node`) |
| Right-click | Zoom out to parent (`_view_root = _view_root.parent`) |
| Right-click at root | Reset to full tree |
| Hover | Show tooltip: name, bytes, count, avg size, % of total |

**Tooltip content (allocation mode):**
```
<function_name>
Bytes  : <total_bytes>  (<pct>%)
Allocs : <count>
Avg    : <avg_bytes>
PC     : 0x<pc>
```

### 5.6 Call-Path Aggregation Table

**Model:** `_CallPathTableModel(QAbstractTableModel)`

| Column | Content |
|--------|---------|
| `Call Path (Frame0 → Frame1 → …)` | Resolved function names joined by `→` |
| `Total Bytes` | Sum of bytes for all allocations with this exact call path |
| `Count` | Number of allocations with this exact call path |
| `Avg Size` | `Total Bytes / Count` |
| `% of Total` | `Total Bytes / grand_total × 100` |

**Aggregation:** Each unique tuple of PCs is one row. Rows sorted by `Total Bytes`
descending.

### 5.7 Empty-State Message

When `self._layout` is empty (no allocation call-stack data in the trace), the flamegraph
renders:

```
No allocation data
Load a trace with CONFIG_ZTRACER_HEAP_CALLSTACK=y
then click "Resolve Symbols"
```

**Important:** This message is a **hardcoded legacy hint** in the presentation layer.
It is displayed whenever `_alloc_callstacks` is empty — regardless of whether
`CONFIG_ZTRACER_HEAP_CALLSTACK` is actually defined in the firmware's Kconfig. The message
does not represent an active configuration check.

---

## 6. Tab 3 — Thread Profiling and CPU Flamegraph

### 6.1 Hot Functions
<img width="735" height="824" alt="image" src="https://github.com/user-attachments/assets/e21af29e-8521-471d-85ff-54346c03c47d" />


**Purpose:** Identify the functions where the CPU spends the most time, based on periodic
call-stack sampling.

**Data Source:**
```python
# core/domain/models/trace.py
@property
def thread_callstack_events(self) -> List[tuple]:
    return self.events.get('perf_cs_thread', [])
    # Each event: (ts: float, thread_idx: int, depth: int, pc_lo32: int)
```

**Counting modes:**

| Mode | `exclusive` | What is counted | Use case |
|------|-------------|-----------------|----------|
| **Inclusive** | `False` | Every frame at any depth | Find expensive application-level paths |
| **Exclusive** | `True` | Frame 0 only (preemption point) | Find exact instruction where CPU time is spent |

**Algorithm:**
```python
# Inclusive:
pcs = [pc for _, tidx, depth, pc in events if pc != 0]
# Exclusive:
pcs = [pc for _, tidx, depth, pc in events if pc != 0 and depth == 0]
# Result:
return Counter(pcs).most_common(top_n)
```

### 6.2 CPU Flamegraph Construction
<img width="1098" height="719" alt="image" src="https://github.com/user-attachments/assets/2cede17f-1250-4120-b657-d14a3379b1d1" />


```python
def _build_cpu_flame_tree(td: TraceData, thread_idx_filter: int,
                          resolver: Optional[_ElfResolver]) -> _FlameNode:
```

**Algorithm:**
1. Group `perf_cs_thread` events by `(round(ts, 2), tidx)` — events within 10 ms are one sample.
2. For each sample, build a `frames_dict = {depth: pc}`.
3. Walk depths in **descending order** (deepest frame first → root at bottom).
4. Build the tree: root → deepest frame → … → Frame 0 (preemption point).
5. `node.total_bytes` stores **sample count** (not bytes) for layout compatibility.

**Width semantics:** In CPU mode, width = sample count = proxy for CPU time.

**Tree structure:**
```
root ('All Samples')
└── z_thread_entry          ← deepest frame (bottom of stack)
    └── cam_encoder_fn
        └── encode_slice
            └── <preemption point>   ← Frame 0 (top of stack)
```

### 6.3 CPU Flamegraph Rendering

The same `_FlamegraphWidget` is used with `cpu_mode=True`:

**Color palette:** Standard flame graph warm palette (red-orange-yellow):
```python
hue = 15 + int(h * 0.45)   # 15–60 degrees (red-orange to yellow)
sat = 210 + (h % 45)        # 210–255 (vivid)
val = 185 + (h % 70)        # 185–255 (bright)
```

**Tooltip content (CPU mode):**
```
<function_name>
Samples : <count>  (<pct>% of CPU time)
PC      : 0x<pc>
```

---

## 7. ExecutionProfiler — Domain Analytics

**Source file:** `core/domain/analytics/execution_profiler.py`

### 7.1 API

```python
class ExecutionProfiler:
    def __init__(self, callstack_events: List[tuple]) -> None:
        self._events = callstack_events
```

| Method | Signature | Purpose |
|--------|-----------|---------|
| `hot_functions` | `(thread_idx=None, exclusive=False, top_n=20) → List[Tuple[int, int]]` | Returns `[(pc, count)]` sorted by frequency |
| `thread_callstack_samples` | `(thread_idx: int) → List[Tuple[float, List[int]]]` | Returns `[(ts, [pc0, pc1, ...])]` grouped samples |
| `active_thread_indices` | `() → List[int]` | Sorted list of thread indices with call-stack data |
| `cpu_time_by_thread` | `() → Dict[int, int]` | `{thread_idx: exclusive_sample_count}` |

### 7.2 `thread_callstack_samples` Algorithm

```python
def thread_callstack_samples(self, thread_idx: int):
    evs = [(ts, depth, pc) for ts, tidx, depth, pc in self._events
           if tidx == thread_idx]
    # Group consecutive frames within 10 ms into one sample
    for ts, depth, pc in sorted(evs, key=lambda x: (x[0], x[1])):
        if current_ts is None or abs(ts - current_ts) > 0.01:
            # New sample
            samples.append((current_ts, current_frames[:]))
            current_ts = ts
            current_frames = [0] * 8
        if depth < len(current_frames):
            current_frames[depth] = pc
```

**Call stack depth limit:** `current_frames = [0] * 8` — maximum 8 frames per sample.

### 7.3 `TraceData` Delegators

Both methods are exposed as delegators on `TraceData` to maintain the legacy interface:

```python
# core/domain/models/trace.py
def hot_functions(self, thread_idx=None, exclusive=False, top_n=20):
    from domain.analytics.execution_profiler import ExecutionProfiler
    return ExecutionProfiler(self.thread_callstack_events).hot_functions(
        thread_idx, exclusive, top_n)

def thread_callstack_samples(self, thread_idx: int):
    from domain.analytics.execution_profiler import ExecutionProfiler
    return ExecutionProfiler(self.thread_callstack_events).thread_callstack_samples(
        thread_idx)
```

**Design rationale:** `ExecutionProfiler` contains the algorithms (testable, no UI
dependencies). `TraceData` exposes delegator wrappers so presentation widgets can query
without importing `ExecutionProfiler` directly. The lazy import avoids circular imports.

---

## 8. Configuration Reference

### 8.1 Flamegraph Constants

| Constant | Value | Description |
|----------|-------|-------------|
| `_PL, _PR, _PT, _PB` | `4, 4, 4, 20` | Flamegraph padding (px) |
| Culling threshold | `4e-4` | Skip nodes narrower than 0.04% of total |
| `top_n` | `20` | Default hot function ranking count |
| Sample grouping | `0.01` | 10 ms grouping threshold for consecutive frames |
| Max call stack depth | `8` | Maximum frames stored per sample |

### 8.2 Probe Events Required

| Feature | Required Events | Probe Config |
|---------|----------------|--------------|
| Heap Allocations (Tab 1) | `_alloc_callstacks` | Heap allocation hooks enabled |
| Allocation Flamegraph (Tab 2) | `_alloc_callstacks` | Heap allocation hooks enabled |
| Hot Functions (Tab 3) | `perf_cs_thread` | `CONFIG_ZTRACER_PROBE=y` |
| CPU Flamegraph (Tab 3) | `perf_cs_thread` | `CONFIG_ZTRACER_PROBE=y` |

### 8.3 Symbol Resolution Requirements

| Requirement | Description |
|-------------|-------------|
| `addr2line` on PATH | Required for symbol resolution. Install via `binutils`. |
| `zephyr.elf` | ELF file from the firmware build (`build/zephyr/zephyr.elf`). |
| `-i` flag | Mandatory for correct inline function attribution. |
| `-C` flag | Mandatory for C++ name demangling. |

---

## 9. Diagnostic Workflows

### 9.1 Finding Allocation Hotspots

1. Load a trace and click **"Resolve Symbols"** (provide `zephyr.elf`).
2. Open **Tab 2 (Allocation Flamegraph)**.
3. The widest node at the top of the flamegraph is the allocation site consuming the most bytes.
4. Click the node to zoom in and see the full call path.
5. Cross-reference with the **Call-Path Table** for exact byte counts.

### 9.2 Detecting Memory Leaks

1. Open **Tab 1 (Heap Allocations)**.
2. Enable the **"Leaked only"** filter.
3. Sort by `Size` descending to find the largest leaked allocations.
4. Click a row to see the full call stack in the **Call Stack Panel**.
5. The **Leak Report** panel shows a ranked summary of leaked call paths.

### 9.3 Finding CPU Hotspots

1. Open **Tab 3 (Thread Profiling)**.
2. Select a thread from the thread filter combo box.
3. Enable **"Exclusive"** mode to find the exact preemption point.
4. Enable **"Inclusive"** mode to find expensive application-level functions.
5. Click a node in the **CPU Flamegraph** to zoom into the call path.

### 9.4 Correlating Memory and CPU

1. Use the **Memory Dashboard** to identify a thread with growing heap usage.
2. Switch to **Heap Profiler → Tab 1**, filter by that thread.
3. Use **Tab 2** to find the call path responsible for the most allocations.
4. Use **Tab 3** to check if that same call path is also a CPU hotspot.

---

## 10. Troubleshooting

### 10.1 Flamegraph Shows "No allocation data"

**Symptom:** Tab 2 shows the empty-state message.

**Cause:** The trace does not contain `_alloc_callstacks` events. This happens when the
heap allocation hooks are not enabled in the firmware.

**Fix:** Ensure the heap allocation tracking is enabled in the firmware probe. The
`_alloc_callstacks` events are populated by the probe's heap hooks.

**Note:** The empty-state message references `CONFIG_ZTRACER_HEAP_CALLSTACK=y` — this is
a legacy hint and may not reflect the actual Kconfig symbol name in the current firmware.

### 10.2 Symbol Resolution Shows Raw Addresses

**Symptom:** Tab 1 shows `0x00012345` instead of function names.

**Cause 1:** `addr2line` is not on the PATH.

**Fix:** Install `binutils`: `sudo apt install binutils`

**Cause 2:** The ELF file was not provided or is from a different build.

**Fix:** Click "Resolve Symbols" and provide the correct `zephyr.elf` from the same
firmware build that generated the trace.

### 10.3 Hot Functions Table is Empty

**Symptom:** Tab 3 shows no hot functions.

**Cause:** The trace does not contain `perf_cs_thread` events.

**Fix:** Ensure `CONFIG_ZTRACER_PROBE=y` in `prj.conf`. The call-stack sampling is
performed by the probe's periodic sampling loop.

### 10.4 CPU Flamegraph Shows Wrong Function Names

**Symptom:** CPU Flamegraph shows `k_current_get` or `??` instead of the real function.

**Cause:** `addr2line` was called without the `-i` flag, causing inline functions to be
misattributed.

**Fix:** Verify that `_ElfResolver.resolve()` uses `addr2line -e <elf> -f -C -i 0x<pc>`.
The `-i` flag is mandatory.

### 10.5 Leak Report Shows False Positives

**Symptom:** The Leak Report shows allocations as leaked that were actually freed.

**Cause:** The trace was stopped before the corresponding free events were captured.
Allocations that occur near the end of the trace may not have their free events captured.

**Fix:** This is expected behavior for allocations that are freed after the trace ends.
Focus on allocations that are leaked throughout the entire trace duration, not just at
the end.

### 10.6 Symbol Resolution is Very Slow

**Symptom:** "Resolving symbols…" takes several minutes.

**Cause:** The trace has a large number of unique PCs (e.g., thousands of unique
allocation sites). Each PC requires one `addr2line` subprocess call.

**Fix:** This is a known limitation. The `SymbolResolverWorker` processes PCs in batch
on a background thread, so the UI remains responsive. Consider reducing the number of
unique allocation sites by using fewer distinct call paths in the application.
