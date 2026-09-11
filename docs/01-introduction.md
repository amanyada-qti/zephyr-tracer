<!-- SPDX-License-Identifier: Apache-2.0 -->

# 1. zTracer Overview

---

## Table of Contents

1. [Why zTracer for Zephyr RTOS?](#1-why-ztracer-for-zephyr-rtos)
2. [Competitive Positioning](#2-competitive-positioning)
3. [zTracer Features](#3-ztracer-features)
4. [What zTracer Offers — Use Cases](#4-what-ztracer-offers--use-cases)

---

## 1.1 Why zTracer for Zephyr RTOS?

Zephyr RTOS is a open-source real-time operating system designed for
resource-constrained embedded systems — from microcontrollers to application processors.
As Zephyr-based products grow in complexity (multi-core SMP, multimedia pipelines, wireless
stacks, camera subsystems), engineers face a fundamental challenge: **understanding what the
system is actually doing at runtime**.

Traditional debugging approaches — JTAG breakpoints, `printk` logging, LED toggles — are
either too intrusive (they alter timing), too coarse (they miss microsecond-level events),
or too narrow (they show one thread at a time). What engineers need is a **passive, always-on,
system-wide observability tool** that captures the full runtime behavior of the RTOS without
disturbing it.

**zTracer was built to fill this gap specifically for Zephyr.**

### 1.1.1 Design Philosophy

zTracer is built on three principles:

| Principle | Implementation |
|-----------|----------------|
| **Zero application intrusion** | The firmware probe runs as a background Zephyr service. No application code changes are required. |
| **Passive observation** | The probe reads kernel scheduler hooks and memory allocator callbacks — it does not inject code into application threads. |
| **Full-system visibility** | Every CPU core, every thread, every memory allocation, and every context switch is captured simultaneously. |

### 1.1.2 What Makes zTracer Unique for Zephyr

zTracer is not a generic profiler adapted for Zephyr — it is **purpose-built for the Zephyr
kernel internals**:

- It instruments Zephyr's native **CTF (Common Trace Format)** tracing subsystem, which is
  already built into the kernel. No custom kernel modifications are needed beyond a small patch
  that adds `cpu_id` and `priority` fields to context-switch events.

- It understands Zephyr-specific concepts: **thread priority levels**, **memory slabs**,
  **kernel guard bands**, **XIP (Execute-In-Place) builds**, **MMU page tables**, and
  **demand paging** — all of which are surfaced directly in the dashboards.

- It captures **SMP (Symmetric Multi-Processing)** scheduling across all CPU cores
  simultaneously, showing exactly which thread ran on which core at every nanosecond.

- It integrates with Zephyr's **heap allocator** to provide per-thread allocation tracking
  with call-stack attribution — without requiring any changes to `k_malloc` / `k_free` calls.

---

## 1.2 Competitive Positioning

The following table compares zTracer against the most commonly used RTOS profiling and
tracing tools in the embedded industry.

| Feature | **zTracer** | Percepio Tracealyzer | SEGGER SystemView | Eclipse TraceCompass | Perfetto |
|---------|-------------|---------------------|-------------------|---------------------|---------|
| **Target RTOS** | Zephyr (native) | FreeRTOS, Zephyr, others | FreeRTOS, embOS, Zephyr | Linux, LTTng | Android, Linux |
| **Zephyr-native integration** | ✅ Uses Zephyr CTF subsystem | ⚠️ Requires Percepio shim layer | ⚠️ Requires SEGGER RTT + shim | ❌ Linux only | ❌ Android/Linux only |
| **Zero application code changes** | ✅ Background service | ❌ Requires `vTraceEnable()` in app | ❌ Requires `SEGGER_SYSVIEW_Start()` | ✅ Kernel-level | ✅ Kernel-level |
| **SMP multi-core support** | ✅ All cores simultaneously | ⚠️ Limited SMP support | ⚠️ Limited SMP support | ✅ Full SMP | ✅ Full SMP |
| **Per-thread heap tracking** | ✅ With call-stack attribution | ⚠️ Aggregate only | ❌ Not available | ❌ Not available | ⚠️ Limited |
| **Memory slab monitoring** | ✅ Zephyr slab allocator | ❌ Not Zephyr-specific | ❌ Not Zephyr-specific | ❌ Not available | ❌ Not available |
| **Stack overflow detection** | ✅ HWM tracking per thread | ✅ Available | ✅ Available | ❌ Not available | ❌ Not available |
| **CPU flamegraph** | ✅ Call-stack sampling | ❌ Not available | ❌ Not available | ✅ Available | ✅ Available |
| **Allocation flamegraph** | ✅ Per-allocation call path | ⚠️ Limited | ❌ Not available | ❌ Not available | ⚠️ Limited |
| **Live streaming mode** | ✅ Real-time dashboard | ✅ Available | ✅ Available | ❌ Post-process only | ❌ Post-process only |
| **Open source** | ✅ Apache-2.0 | ❌ Commercial | ❌ Commercial | ✅ EPL-2.0 | ✅ Apache-2.0 |
| **No hardware probe required** | ✅ UART/PTY only | ⚠️ J-Link recommended | ⚠️ J-Link required | ✅ Software only | ✅ Software only |
| **Qualcomm SoC support** | ✅ Cortex-A53 SMP | ⚠️ Generic ARM | ⚠️ Generic ARM | ⚠️ Generic | ⚠️ Generic |

### 1.2.1 Key Differentiators

**vs. Percepio Tracealyzer:**
Tracealyzer is a mature commercial tool with broad RTOS support. However, it requires
application-level initialization code (`vTraceEnable()`), uses a proprietary streaming
format, and its Zephyr support is provided through a compatibility shim rather than native
integration. zTracer uses Zephyr's own CTF subsystem and requires zero application changes.

**vs. SEGGER SystemView:**
SystemView is tightly coupled to SEGGER's J-Link hardware probe and RTT (Real-Time Transfer)
protocol. It provides excellent real-time visualization but requires SEGGER hardware and
application-level initialization. zTracer works over standard UART/PTY with no special
hardware.

**vs. Eclipse TraceCompass:**
TraceCompass is a powerful open-source analysis framework for Linux LTTng traces. It has no
native Zephyr support and cannot capture Zephyr-specific events (slabs, guard bands, XIP,
Zephyr thread priorities). zTracer is purpose-built for Zephyr's event model.

---

## 1.3 zTracer Features

### 1.3.1 Firmware Probe Features

| Feature | Description | Kconfig Option |
|---------|-------------|----------------|
| **CPU load monitoring** | Per-core utilization percentage, sampled every 2 seconds | `CONFIG_ZTRACER_PROBE_MOD_PERIOD_MS` |
| **Thread scheduling** | Every context switch captured with CPU ID, thread ID, and priority | Enabled by CTF patch |
| **Thread migration tracking** | Detects when a thread moves between CPU cores | `perf_migration` events |
| **Per-thread stack HWM** | Stack high-watermark per thread, sampled periodically | `perf_thread_stack` events |
| **Per-thread heap tracking** | Outstanding heap bytes per thread | `perf_heap_tid_alloc/free` events |
| **Heap allocation call stacks** | Full call stack for every `k_malloc` call | `_alloc_callstacks` events |
| **CPU call-stack sampling** | Periodic call-stack snapshots for CPU flamegraph | `perf_cs_thread` events |
| **Memory slab monitoring** | Zephyr slab allocator used/free/max blocks | `perf_slab_*` events |
| **Physical RAM tracking** | Used and free physical RAM | `perf_phys_ram` events |
| **ROM/Flash usage** | Binary size and total flash capacity | `perf_rom_*` events |
| **MMU status** | MMU enabled/disabled, page size | `perf_mmu_status` events |
| **Hardware stack protection** | Guard band size and count | `perf_guard_band_size` events |
| **Virtual/Physical address space** | VAS and PAS sizes | `perf_vas_pas` events |
| **Demand paging** | Page fault count and free page frames | `perf_page_faults/frames` events |
| **ISR tracking** | Interrupt service routine enter/exit events | `isr_enter/exit` events |

### 1.3.2 Visualizer Features

| Feature | Dashboard | Description |
|---------|-----------|-------------|
| **CPU Core Timeline** | CPU Dashboard | Per-core thread execution lanes with colored blocks |
| **CPU Load Curves** | CPU Dashboard | Per-core utilization percentage over time |
| **Thread State Timeline** | CPU Dashboard | RUNNING / READY / BLOCKED state per thread |
| **Range Selection** | CPU Dashboard | Two-click time range with statistical summary |
| **Thread Legend** | CPU Dashboard | Color-coded thread index with name mapping |
| **Selection Details** | CPU Dashboard | Thread metadata, utilization, migrations for selected segment |
| **Event Table** | CPU Dashboard | Searchable, sortable log of all parsed CTF events |
| **Per-Thread Stack Chart** | Memory Dashboard | Stack HWM over time per thread |
| **Per-Thread Heap Chart** | Memory Dashboard | Outstanding heap bytes over time per thread |
| **Memory Slab Chart** | Memory Dashboard | Slab used/free/max blocks over time |
| **Dynamic RAM Chart** | Memory Dashboard | Combined heap+slab as % of physical RAM |
| **System Overview** | Memory Dashboard | ROM, MMU, guard bands, VAS/PAS, demand paging metrics |
| **Heap Allocation Table** | Heap Profiler | Individual allocations with thread, size, call stack, leak flag |
| **Allocation Flamegraph** | Heap Profiler | Call-path tree weighted by bytes allocated |
| **Leak Report** | Heap Profiler | Ranked summary of unfreed allocations |
| **Hot Functions Table** | Heap Profiler | CPU time per function (inclusive and exclusive modes) |
| **CPU Flamegraph** | Heap Profiler | Call-stack tree weighted by CPU sample count |
| **Live Streaming Mode** | All | Real-time dashboard updated as trace data arrives |
| **Post-Process Mode** | All | Offline analysis of captured `.txt` trace files |
| **Symbol Resolution** | Heap Profiler | `addr2line` integration for function name resolution |
| **Perfetto Export** | Utility | Convert trace to Perfetto JSON for Chrome tracing UI |

---

## 1.4 What zTracer Offers — Use Cases

The following use cases describe how zTracer's dashboards help engineers diagnose real
embedded system problems. Each use case references the dashboard section where the analysis
is performed.

> **Note:** Screenshots from the dashboards can be attached alongside each use case to
> illustrate the visual indicators described below.

---

### Use Case 1: CPU Saturation Diagnosis

**Problem:** The system is experiencing latency spikes. Engineers suspect the CPU is
overloaded but cannot identify which thread is responsible.

**How zTracer helps:**

1. Open the **CPU Dashboard → CPU Load Section**.
2. The load curves show per-core utilization over time. A sustained 100% load on all cores
   confirms CPU saturation.

   > *[Screenshot: CPU Load section showing all cores at 100% during a latency spike window]*

3. Use **Range Selection** to draw a box around the saturated window.
4. The **Range Summary** panel shows:
   - Average load per core during the selected window.
   - Top 4 threads by execution time in the window.
   - Total context switches and migrations.

   > *[Screenshot: Range Summary panel showing top threads and per-core load averages]*

5. The dominant thread in the Top 4 list is the saturation source.
6. Switch to the **Thread State Timeline** and zoom into that thread to see if it is
   continuously RUNNING (CPU-bound) or alternating RUNNING/READY (scheduling contention).

**Outcome:** Engineer identifies the CPU-bound thread and its scheduling pattern in under
5 minutes, without modifying application code.

---

### Use Case 2: Scheduling Latency Measurement

**Problem:** A real-time thread is missing its deadline. The thread wakes up on time but
does not execute immediately.

**How zTracer helps:**

1. Open the **CPU Dashboard → Thread State Timeline**.
2. Zoom in to the Detail Mode (< 100 ms window) around the deadline miss.

   > *[Screenshot: Thread State Timeline in Detail Mode showing BLOCKED → READY → RUNNING transitions]*

3. Find the affected thread. The READY state block (yellow-green) between the BLOCKED and
   RUNNING states represents the **scheduling latency** — the time the thread was runnable
   but not yet scheduled.
4. The `cause` field on the BLOCKED segment shows the blocking event (e.g., `k_sleep_enter`,
   `semaphore_take_blocking`).
5. Compare the READY duration against the thread's deadline requirement.

**Outcome:** Engineer measures exact scheduling latency in nanoseconds and identifies whether
the delay is caused by a higher-priority thread holding the CPU or by scheduling policy.

---

### Use Case 3: SMP Load Imbalance Detection

**Problem:** The system has 3 CPU cores but performance is not scaling as expected.

**How zTracer helps:**

1. Open the **CPU Dashboard → CPU Core Lanes**.
2. Observe the thread distribution across CPU 0, CPU 1, and CPU 2.

   > *[Screenshot: CPU Core Lanes showing CPU 0 densely packed while CPU 2 is mostly idle]*

3. If one core is densely packed with thread blocks while others are sparse, the workload
   is not balanced.
4. Open the **CPU Load Section** to confirm: one core at 90%+ while others are at 20%.
5. Check the **Range Summary** for migration count — a low migration count confirms threads
   are pinned to one core.

**Outcome:** Engineer identifies thread affinity settings or priority configurations that
prevent load balancing and adjusts `k_thread_cpu_mask_enable()` calls accordingly.

---

### Use Case 4: Memory Leak Detection

**Problem:** The system runs out of heap memory after several hours of operation. The leak
is not obvious from code review.

**How zTracer helps:**

1. Open the **Memory Dashboard → Quadrant B (Per-Thread Heap)**.
2. Enable all threads in the selector.
3. Look for a thread whose outstanding heap bytes grow monotonically without decreasing.

   > *[Screenshot: Per-Thread Heap chart showing one thread's line rising continuously while others are flat]*

4. Note the thread name (e.g., `cam_encoder`).
5. Switch to the **Heap Profiler → Tab 1 (Heap Allocations)**.
6. Filter by the `cam_encoder` thread.
7. Enable the **"Leaked only"** filter to show only allocations without a corresponding free.
8. Sort by `Size` descending to find the largest leaked allocations.

   > *[Screenshot: Heap Allocations table filtered to leaked allocations for cam_encoder thread]*

9. Click a leaked allocation row to see the full call stack in the **Call Stack Panel**.
10. The **Leak Report** panel shows a ranked summary of leaked call paths.

**Outcome:** Engineer identifies the exact function and line number responsible for the leak
in under 10 minutes, without adding any `printk` statements.

---

### Use Case 5: Stack Overflow Risk Assessment

**Problem:** The system occasionally crashes with a hard fault. Stack overflow is suspected
but not confirmed.

**How zTracer helps:**

1. Open the **Memory Dashboard → Quadrant A (Per-Thread Stack)**.
2. Enable all threads in the selector.
3. Look for threads where the stack HWM line is close to the allocated stack size.

   > *[Screenshot: Per-Thread Stack chart showing one thread's HWM approaching the allocated size line]*

4. The **System Overview** panel shows hardware stack protection status (guard bands).
5. If `hw_stack_protection = True`, a guard band violation would have triggered a fault.
6. Use the **Selection Details** panel (click a segment in the CPU Timeline) to see
   `Stack HWM` for the selected thread at the moment of the crash.

**Outcome:** Engineer confirms which thread is at risk of stack overflow and increases its
stack allocation in `prj.conf` before the next release.

---

### Use Case 6: Allocation Hotspot Identification

**Problem:** The system's heap usage is higher than expected. Engineers need to find which
code path is allocating the most memory.

**How zTracer helps:**

1. Open the **Heap Profiler → Tab 2 (Allocation Flamegraph)**.
2. The flamegraph shows call paths weighted by bytes allocated. The widest node at the top
   is the allocation site consuming the most memory.

   > *[Screenshot: Allocation Flamegraph showing a wide node for encode_slice → k_malloc]*

3. Click the widest node to zoom into its subtree and see the full call path.
4. The **Call-Path Aggregation Table** below the flamegraph shows exact byte counts and
   allocation counts per unique call path.
5. Cross-reference with the **Memory Dashboard → Quadrant B** to confirm the thread
   attribution.

**Outcome:** Engineer identifies the specific function responsible for excessive allocations
and optimizes it (e.g., by using a pre-allocated buffer pool instead of dynamic allocation).

---

### Use Case 7: CPU Hotspot Profiling

**Problem:** A multimedia pipeline is consuming more CPU than expected. Engineers need to
find the hottest functions.

**How zTracer helps:**

1. Open the **Heap Profiler → Tab 3 (Thread Profiling)**.
2. Select the target thread (e.g., `cam_encoder`) from the thread filter.
3. Enable **Exclusive mode** to find the exact instruction where CPU time is spent.

   > *[Screenshot: Hot Functions table showing encode_slice at 45% exclusive CPU time]*

4. The **CPU Flamegraph** shows the full call-stack tree weighted by sample count.
5. Click a node to zoom into the subtree and identify the hot call path.
6. Switch to **Inclusive mode** to find expensive application-level functions that call
   many sub-functions.

**Outcome:** Engineer identifies the hot function, profiles it with a targeted optimization,
and verifies the improvement by comparing CPU flamegraphs before and after.

---

### Use Case 8: Kernel Slab Exhaustion Prevention

**Problem:** The system occasionally fails to create new kernel objects (semaphores, message
queues). The root cause is unknown.

**How zTracer helps:**

1. Open the **Memory Dashboard → Quadrant C (Memory Slab)**.
2. Observe the Used blocks line approaching the Max blocks line.

   > *[Screenshot: Memory Slab chart showing Used blocks reaching Max blocks during a burst]*

3. Identify the time window when slab exhaustion occurs.
4. Switch to the **CPU Dashboard** and use **Range Selection** to select that window.
5. The **Range Summary** shows which threads were most active during the exhaustion window.
6. Cross-reference with the **Event Table** to find `k_sem_init` or `k_msgq_init` calls
   that triggered the burst of slab allocations.

**Outcome:** Engineer identifies the code path that creates too many kernel objects and
refactors it to use a pre-allocated object pool.