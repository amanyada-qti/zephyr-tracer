# zTracer — Zephyr System-Wide Profiling & Tracing

A lightweight, passive, zero-dependency profiling system for Zephyr RTOS.  
Runs as a background service — no application code changes required.

---

## How It Works

```
TARGET (Zephyr RTOS)                        HOST
─────────────────────────────────────────   ──────────────────────────────
  Any Zephyr App  +  zTracer Probe          zTracer Visualizer (Python)
       │                   │
       │ context switches  │ perf_* events (every 1s)
       └───────────────────┴──── CTF binary over UART ──────────────────▶
                                                         ┌─────────────────┐
                                                         │ Qt Post-Process │
                                                         │ Live Dashboard  │
                                                         └─────────────────┘
```

**Two event sources:**
- **Push (kernel)** — `thread_switched_in/out` on every context switch (carries `cpu_id`, `thread_id`, `prio`, `name`)
- **Poll (probe)** — all `perf_*` events emitted every `CONFIG_ZTRACER_PROBE_MOD_CPU_LOAD_INTERVAL_MS` (default 1000 ms)

---

## Quick Start

```bash
# 1. Apply the CTF patch (once, to your Zephyr source tree)
cd $ZEPHYR_BASE
git apply $ZEPHYR_WORKSPACE/zTracer/zephyr_patches/ztracer_ctf_changes.patch

# 2. Build and run on QEMU SMP
cd $ZEPHYR_WORKSPACE/zTracer
west build -b qemu_cortex_a53/qemu_cortex_a53/smp -p always . -- -DQEMU_PTY=y
west build -t run
# Note the /dev/pts/XX path printed by QEMU.

# 3. Capture CTF stream (Terminal 2)
rm -rf ctf/ && mkdir -p ctf/
cp $ZEPHYR_BASE/subsys/tracing/ctf/tsdl/metadata ctf/
stty -F /dev/pts/XX raw -echo && cat /dev/pts/XX > ctf/channel0_0
# Ctrl+C to stop capture, then stop QEMU.

# 4a. Post-process analyzer (recommended)
babeltrace2 ctf/ > trace.txt
python ztracer_visualizer/post_process/main.py --file trace.txt

# 4b. Live real-time dashboard (while QEMU is running)
python ztracer_visualizer/live/main.py --ctf ctf/ --interval 2.0
```

---

## Integration (Target Side)

Zero C code changes. Add to your project:

**`CMakeLists.txt`**
```cmake
add_subdirectory(ztracer_probe)
```

**`Kconfig`**
```
rsource "ztracer_probe/Kconfig"
```

**`prj.conf`** — minimum required:
```
CONFIG_ZTRACER_PROBE_MOD_ENABLED=y
CONFIG_TRACING=y
CONFIG_TRACING_CTF=y
CONFIG_TRACING_BACKEND_UART=y
CONFIG_TRACING_SYNC=y
CONFIG_TRACING_THREAD=y
CONFIG_TRACING_BUFFER_SIZE=128
CONFIG_TRACING_PACKET_MAX_SIZE=128
CONFIG_UART_CONSOLE=y
CONFIG_BOOT_BANNER=n
CONFIG_LOG=n
CONFIG_CPU_LOAD_METRIC=y
CONFIG_THREAD_MONITOR=y
CONFIG_THREAD_NAME=y
CONFIG_THREAD_RUNTIME_STATS=y
CONFIG_SCHED_THREAD_USAGE=y
CONFIG_SCHED_THREAD_USAGE_ALL=y
CONFIG_INIT_STACKS=y
CONFIG_SYS_HEAP_RUNTIME_STATS=y
CONFIG_TIMESLICING=y
```

Optional features:
```
CONFIG_FRAME_POINTER=y          # Heap profiler + thread call stack sampling
CONFIG_MEM_SLAB_TRACE_MAX_UTILIZATION=y
CONFIG_DEMAND_PAGING=y
```

---

## CTF Patch (`zephyr_patches/ztracer_ctf_changes.patch`)

Two changes to Zephyr's CTF subsystem — apply once before building:

| Change | What | Why |
|--------|------|-----|
| `thread_switched_in/out` | Adds `cpu_id` and `prio` fields | Enables accurate SMP CPU timeline and migration detection |
| `named_event_ext` (id `0x0F`) | 60-char name + 4 args (vs 20-char + 2 args) | Supports long `perf_*` event names and multi-value atomic events |

---

## Emitted `perf_*` Events

### Thread & CPU

| Event | arg0 | arg1 | Notes |
|-------|------|------|-------|
| `perf_tid_map` | thread_idx | tid (lo32) | Index → TID mapping |
| `perf_tname0..3` | thread_idx | 4-byte ASCII chunk | Thread name (4 chunks = 16 chars) |
| `perf_thread_prio` | thread_idx | priority | Base scheduling priority |
| `perf_thread_cpu` | cpu_id | thread_idx | Current CPU assignment |
| `perf_migration` | new_cpu_id | thread_idx | Cross-core migration event |
| `perf_thread_util` | thread_idx | util% | CPU util % (wall-clock denominator) |
| `perf_thread_exec` | thread_idx | exec_cycles (lo32) | Cumulative execution cycles |
| `perf_cpu_load` | cpu_id | load% | Per-CPU idle-based load % |
| `perf_cpu_exec` | cpu_id | exec_delta | **Delta** exec cycles this interval (wrap-safe) |
| `perf_cpu_total` | cpu_id | total_delta | **Delta** total cycles this interval (wrap-safe) |
| `perf_cpu_inst` | cpu_id | inst_count | IPC proxy (QEMU: estimated; real silicon: `PMICNTR_EL0`) |
| `perf_sys_util` | util% | 0 | System-wide non-idle CPU fraction |

> **Note:** `perf_cpu_exec` and `perf_cpu_total` emit **per-interval deltas** (not absolute lo32 values). The viewer sums all deltas — no wrap-correction needed.

### Stack & Memory

| Event | arg0 | arg1 | Notes |
|-------|------|------|-------|
| `perf_stack_alloc` | thread_idx | allocated_bytes | Per-thread stack size (from `stack_info.size`) |
| `perf_thread_stack` | thread_idx | hwm_bytes | Stack high-watermark (requires `CONFIG_INIT_STACKS=y`) |
| `perf_heap_alloc` | 0 | allocated_bytes | System heap current allocation |
| `perf_heap_free` | 0 | free_bytes | System heap free bytes |
| `perf_heap_max` | 0 | peak_bytes | System heap high-watermark |
| `perf_heap_pool` | pool_size_bytes | 0 | Configured `CONFIG_HEAP_MEM_POOL_SIZE` (exact, every interval) |
| `perf_slab_used/free/max` | slab_idx | blocks | Per-slab block counts |
| `perf_slab_info` | slab_idx | num_blocks | Per-slab total capacity (every interval) |
| `perf_ram_used` | dyn_used | heap_bytes | Dynamic RAM (heap + slabs) |
| `perf_phys_ram` | static_used | static_free | Physical RAM from linker symbols |

### Heap Profiler & Call Stack (requires `CONFIG_FRAME_POINTER=y`)

| Event | arg0 | arg1 | Notes |
|-------|------|------|-------|
| `perf_heap_tid_alloc` | tid (lo32) | size_bytes | Per-thread heap allocation |
| `perf_heap_tid_free` | tid (lo32) | size_bytes | Per-thread heap free |
| `perf_heap_alloc_seq` | seq_id (24-bit) | ptr (lo32) | Links sequence to pointer |
| `perf_heap_cs` | `(seq\|depth<<24)` | PC (lo32) | ARM64 FP chain frame at alloc site |
| `perf_cs_thread` | `(tidx\|depth<<16)` | PC (lo32) | Periodic thread call stack sample |

---

## Qt Viewer — Dashboard Panels

### CPU Dashboard

| Panel | What it shows |
|-------|--------------|
| **CPU Timeline** | Thread segments per CPU core — built from native `thread_switched_in/out` events |
| **Thread Representation** | Color-coded legend mapping thread names to their timeline colors |
| **Selection Details** | Click any segment to see: **Thread Level** (util%, migrations, priority, stack allocated, stack usage at timestamp, heap at timestamp) · **System Wide** (CPU load, exec/total cycles, all-thread migrations, trace metadata) |
| **Event Table** | All CTF events in chronological order — `perf_*`, `thread_switched_in/out`, `isr_enter/exit`, `idle`, `thread_create/abort` — with decoded Arg0/Arg1 per event type |

### Memory Dashboard

Four quadrants + System Overview panel:

| Quadrant | Title | What it shows |
|----------|-------|--------------|
| **Q1** (top-left) | Per-Thread Stack Usage | Stack high-watermark per thread over time — filterable by Top N or thread name |
| **Q2** (top-right) | Per-Thread Heap Usage | Outstanding heap bytes per thread over time (requires `CONFIG_FRAME_POINTER=y`) — filterable by Top N |
| **Q3** (bottom-left) | Memory Slab | Used blocks, free blocks, and high-watermark per slab over time |
| **Q4** (bottom-right) | Dynamic RAM Usage % | Combined heap + slab utilization as % of total pool capacity |
| **System Overview** | (bottom panel) | Snapshot: physical RAM, static image size, heap pool, slab capacity, MMU status, page size, VAS/PAS, ROM/Flash usage |

### Heap Profiler Window

Four tabs (requires `CONFIG_FRAME_POINTER=y`):

| Tab | What it shows |
|-----|--------------|
| **Heap Allocations** | Allocation table (address, size, thread, call stack) · Call stack panel (ARM64 FP chain resolved via `addr2line`) · Leak report (allocations without matching free) |
| **Allocation Flamegraph** | Call-path tree weighted by allocated bytes — identifies which code paths allocate the most memory |
| **Call-Chain Ledger** | Per-thread call-chain memory accounting — tracks alloc/free ownership and cross-chain free attribution |
| **Thread Profiling & CPU Flame Graph** | Hot functions (inclusive + exclusive counts) · CPU flame graph showing where each thread spends its time |

---

## Demo Workload (`dummy_apps/`)

Seven modules simulating real embedded subsystems — for demonstration only.
See **[`dummy_apps/README.md`](../dummy_apps/README.md)** for the full module reference
(thread names, SYS_INIT priorities, scenario selectors).

Enable all modules in `prj.conf`:

```
CONFIG_DUMMY_APPS_ENABLED=y
CONFIG_DUMMY_CAMERA_ENABLED=y   # cam_capture, cam_isp, cam_encoder
CONFIG_DUMMY_AUDIO_ENABLED=y    # aud_decoder, aud_mixer
CONFIG_DUMMY_NETWORK_ENABLED=y  # net_rx, net_tx
CONFIG_DUMMY_DISPLAY_ENABLED=y  # disp_render
CONFIG_DUMMY_SENSOR_ENABLED=y   # sns_poll, sns_proc
CONFIG_DUMMY_SYNC_ENABLED=y     # sync_waiter, mutex_low, mutex_high
CONFIG_DUMMY_MEM_TEST_ENABLED=y # mem_test (A/B/C/D Call-Chain Ledger test)
```

---

## Dependencies

| | Requirement |
|-|-------------|
| **Zephyr** | v4.3.0+ with CTF patch applied |
| **Zephyr SDK** | v0.17.4 |
| **QEMU** | `sudo apt install qemu-system-arm` |
| **babeltrace2** | `sudo apt install babeltrace2` |
| **Python** | `pip install -r ztracer_visualizer/requirements.txt` |
| **OS** | Linux (PTY capture + babeltrace2) |

> For full environment setup, see [`docs/05-developer-guide.md`](../docs/05-developer-guide.md) §2.
