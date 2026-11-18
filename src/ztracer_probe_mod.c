/* SPDX-License-Identifier: BSD-3-Clause */
/*
 * ztracer_probe_mod.c — system-wide CPU load, thread, and memory monitor
 *
 * Passive background observer; discovers all threads via k_thread_foreach_unlocked().
 * Starts automatically via SYS_INIT. Emits CTF named events prefixed with "perf_":
 *
 *   CPU & thread:  perf_cpu_load, perf_thread_cpu, perf_migration,
 *                  perf_thread_prio, perf_thread_util, perf_thread_stack,
 *                  perf_thread_exec, perf_cpu_exec, perf_cpu_total,
 *                  perf_sys_exec, perf_sys_util
 *   Memory:        perf_heap_*, perf_slab_*, perf_ram_*
 */

#include "ztracer_probe_mod.h"

#if defined(CONFIG_ZTRACER_FP_WALK)
#include "ztracer_fp_walk.h"   /* zt_fpword_t, ZT_FP_SELF/NEXT/LR, ZT_TCB_FP,
                                 * zt_fp_valid, zt_fp_in_stack, zt_ra_in_text,
                                 * zt_fp_increasing, zt_lr_valid */
#endif

#include <zephyr/kernel.h>
#include <zephyr/kernel_structs.h>   /* thread->base.cpu, thread->stack_info */
#include <zephyr/devicetree.h>       /* Physical RAM */
#include <zephyr/linker/linker-defs.h> /* _end, _image_ram_start, __text_region_start */
#if defined(CONFIG_CPU_LOAD_METRIC)
#include <zephyr/sys/cpu_load.h>     /* cpu_load_metric_get()                */
#endif
#include <zephyr/sys/sys_heap.h>     /* sys_heap_runtime_stats_get()         */
#include <zephyr/sys/printk.h>
#include <zephyr/tracing/tracing.h>
#include <zephyr/init.h>
#include <string.h>
#include <errno.h>
#if defined(CONFIG_DEMAND_PAGING_STATS)
#include <zephyr/kernel/mm/demand_paging.h>
#endif
#if defined(CONFIG_TRACING_BACKEND_RAM)
#include <tracing_core.h>   /* is_tracing_enabled(), tracing_cmd_handle() */
#endif

/* ── Emit helper ─────────────────────────────────────────────────────────── */
/*
 * emit() — safe wrapper around sys_trace_named_event.
 *
 * CTF named_event name field is a fixed 20-byte array (CTF_MAX_STRING_LEN).
 * The string literal passed here must be ≤ 19 chars so that the NUL
 * terminator fits within the 20-byte struct.  sizeof("name") includes the NUL,
 * so the compile-time check is sizeof(name) <= 20.
 *
 * Any name that is exactly 20 chars (sizeof = 21) overflows the struct by one
 * byte, shifting every subsequent event in the CTF stream and causing
 * babeltrace2 to report "No event class with ID" and abort decoding.
 */
#define emit(name, a0, a1)                                                     \
	do {                                                                   \
		BUILD_ASSERT(sizeof(name) <= 20,                               \
			     "zTracer event name > 19 chars: " name);          \
		sys_trace_named_event((name), (a0), (a1));                     \
	} while (0)

/* ── Robust thread-name emission ────────────────────────────────────────────
 *
 * Emit the thread name directly from the probe as compact 4-byte chunks.
 * This keeps event names short (avoids named_event string truncation) and
 * makes name resolution independent of native scheduler events.
 *
 *   perf_tname0(idx, bytes[0..3])
 *   perf_tname1(idx, bytes[4..7])
 *   perf_tname2(idx, bytes[8..11])
 *   perf_tname3(idx, bytes[12..15])
 */
static void zt_emit_thread_name(uint32_t idx, k_tid_t tid)
{
	const char *name = k_thread_name_get(tid);

	if (name == NULL || name[0] == '\0') {
		return;
	}

	for (uint32_t chunk = 0U; chunk < 4U; chunk++) {
		uint32_t packed = 0U;

		for (uint32_t b = 0U; b < 4U; b++) {
			uint32_t pos = chunk * 4U + b;
			uint8_t ch = (uint8_t)name[pos];

			if (ch == 0U) {
				break;
			}

			packed |= ((uint32_t)ch) << (8U * b);
		}

		if (packed == 0U) {
			break;
		}

		switch (chunk) {
		case 0U:
			emit("perf_tname0", idx, packed);
			break;
		case 1U:
			emit("perf_tname1", idx, packed);
			break;
		case 2U:
			emit("perf_tname2", idx, packed);
			break;
		case 3U:
			emit("perf_tname3", idx, packed);
			break;
		default:
			break;
		}
	}
}

/* ── Thread table ─────────────────────────────────────────────────────────── */
/*
 * ZT_MAX_THREADS: maximum number of threads tracked per boot.
 *
 * Slots are retired when a thread exits and are NEVER reused.  This is
 * intentional: the parser (line_tokenizer.py) stores one name and one tid
 * per index in last-write-wins dictionaries.  If a slot were reused, the
 * new thread's name would overwrite the old one for the entire trace, and
 * all per-thread metrics (util, stack, call stacks) would be merged onto
 * a single timeline row.
 *
 * When the table is full, a one-time printk warning is emitted and new
 * threads are silently ignored.
 */
#define ZT_MAX_THREADS     50U   /* max threads tracked per boot */
#define ZT_CPU_NONE        0xFFU /* sentinel: CPU not yet observed */

/* Slot state */
#define ZT_SLOT_FREE       0U    /* never used */
#define ZT_SLOT_LIVE       1U    /* thread is alive */
#define ZT_SLOT_RETIRED    2U    /* thread has exited; slot is never reused */

/* ── Call stack depth ────────────────────────────────────────────────────────
 * Number of FP chain frames captured per allocation (heap profiler)
 * and per thread per interval (thread call stack sampling).
 * Frame 0 = direct caller / LR at context switch.
 * Frames 1..N = callers up the stack.
 * Each extra frame adds one perf_heap_cs / perf_cs_thread CTF event.
 * The FP walk validates every frame (VM-window, stack-bounds, increasing-FP,
 * LR-in-text), so a deeper limit never reads past a valid chain.
 */
#define ZT_CALLSTACK_DEPTH 8U

static struct {
	k_tid_t  tid;         /* thread identity (NULL = slot free)    */
	uint64_t exec_prev;   /* execution_cycles at last interval     */
	uint32_t last_cpu;    /* CPU seen at last interval             */
	uint8_t  state;       /* ZT_SLOT_FREE / LIVE / RETIRED         */
} zt_tbl[ZT_MAX_THREADS];

/* One-time overflow warning flag */
static bool zt_tbl_overflow_warned;

/* ── System-wide delta tracking ──────────────────────────────────────────── */
static uint64_t zt_sys_exec_prev;
static uint64_t zt_sys_total_prev;
static bool     zt_init;
static uint64_t zt_wall_prev;   /* wall-clock timestamp at last interval */

/* Emit cycles / ZT_CYCLES_SCALE (KCycles) to fit uint32_t (~19h wrap at 4GHz).
 * Viewer recovers trace-window cycles as (last - first) * ZT_CYCLES_SCALE. */
#define ZT_CYCLES_SCALE 1000U

/* ── CPU count for per-CPU loops ─────────────────────────────────────────────
 * With SMP=n, the Zephyr scheduler only runs threads on CPU 0.
 * k_thread_runtime_stats_cpu_get(c) and cpu_load_metric_get(c) both call
 * __ASSERT(cpu == 0) when SMP is off, so looping to CONFIG_MP_MAX_NUM_CPUS
 * would assert or report CPU 0 multiple times.
 * Use ZT_NUM_CPUS = 1 when SMP is off, regardless of MP_MAX_NUM_CPUS.
 */
#ifdef CONFIG_SMP
#define ZT_NUM_CPUS CONFIG_MP_MAX_NUM_CPUS
#else
#define ZT_NUM_CPUS 1
#endif

/* ── Module state ────────────────────────────────────────────────────────── */
static volatile bool module_running;

/* ── Buffer-full auto-stop ───────────────────────────────────────────────────
 * Tracks whether the auto-stop message has been printed, so it is only
 * printed once even if the monitor loop runs again after the buffer fills.
 */
static bool zt_buf_full_warned;

/* ── Monitor thread ──────────────────────────────────────────────────────── */
K_THREAD_STACK_DEFINE(zt_stack, CONFIG_ZTRACER_PROBE_MOD_STACK_SIZE);
static struct k_thread zt_tcb;
static k_tid_t         zt_tid;

/* ── Thread snapshot ─────────────────────────────────────────────────────────
 * k_thread_foreach_unlocked() releases the thread-monitor spinlock while
 * calling the callback, so trace events can be emitted safely.  However,
 * the callback must not modify the thread table while the iteration is in
 * progress (the list can change between callbacks).
 *
 * Strategy: the callback only copies thread ids into a local snapshot array.
 * All table updates and event emissions happen after the iteration completes.
 */
#define ZT_SNAPSHOT_MAX ZT_MAX_THREADS
static k_tid_t zt_snapshot[ZT_SNAPSHOT_MAX];
static uint32_t zt_snapshot_count;

static void zt_snapshot_cb(const struct k_thread *thread, void *user_data)
{
	ARG_UNUSED(user_data);
	if (zt_snapshot_count < ZT_SNAPSHOT_MAX) {
		zt_snapshot[zt_snapshot_count++] = (k_tid_t)thread;
	}
}

/* ── Thread index assignment ─────────────────────────────────────────────── */
/*
 * Returns the index for tid, or ZT_MAX_THREADS if the table is full.
 * Retired slots are never reused.
 */
static uint32_t zt_get_idx(k_tid_t tid)
{
	/* Search for an existing live slot */
	for (uint32_t i = 0U; i < ZT_MAX_THREADS; i++) {
		if (zt_tbl[i].state == ZT_SLOT_LIVE && zt_tbl[i].tid == tid) {
			return i;
		}
	}

	/* Find a free slot */
	uint32_t idx = ZT_MAX_THREADS;
	for (uint32_t i = 0U; i < ZT_MAX_THREADS; i++) {
		if (zt_tbl[i].state == ZT_SLOT_FREE) {
			idx = i;
			break;
		}
	}

	if (idx >= ZT_MAX_THREADS) {
		if (!zt_tbl_overflow_warned) {
			zt_tbl_overflow_warned = true;
			printk("zTracer: thread table full (%u slots). "
			       "New threads will not be monitored. "
			       "Increase ZT_MAX_THREADS if needed.\n",
			       ZT_MAX_THREADS);
		}
		return ZT_MAX_THREADS;
	}

	zt_tbl[idx].tid       = tid;
	zt_tbl[idx].exec_prev = 0U;
	zt_tbl[idx].last_cpu  = ZT_CPU_NONE;
	zt_tbl[idx].state     = ZT_SLOT_LIVE;

	emit("perf_tid_map", idx, (uint32_t)(uintptr_t)tid);
	zt_emit_thread_name(idx, tid);

	int prio = k_thread_priority_get(tid);
	emit("perf_thread_prio", idx, (uint32_t)(int32_t)prio);

	return idx;
}

/* ── Retire threads that have exited ─────────────────────────────────────────
 * Called after each snapshot.  Any live slot whose tid is not in the snapshot
 * is retired.  Retired slots are never reused (see ZT_MAX_THREADS comment).
 */
static void zt_retire_exited_threads(void)
{
	for (uint32_t i = 0U; i < ZT_MAX_THREADS; i++) {
		if (zt_tbl[i].state != ZT_SLOT_LIVE) {
			continue;
		}

		bool found = false;
		for (uint32_t j = 0U; j < zt_snapshot_count; j++) {
			if (zt_snapshot[j] == zt_tbl[i].tid) {
				found = true;
				break;
			}
		}

		if (!found) {
			zt_tbl[i].state = ZT_SLOT_RETIRED;
		}
	}
}

/* ── Forward declarations ────────────────────────────────────────────────── */
#if defined(CONFIG_ZTRACER_FP_WALK)
static void _zt_emit_thread_callstack(uint32_t thread_idx, k_tid_t tid);
#endif
#if defined(CONFIG_ZTRACER_HEAP_LEDGER)
static void _zt_emit_shadow_ovf_if_needed(void);
#endif

/* ── Buffer-full check ───────────────────────────────────────────────────────
 * Returns true if the RAM tracing buffer is at least 99% full.
 * When full, the probe turns tracing off and prints a one-time message.
 * Only compiled when the RAM backend is selected.
 */
#if defined(CONFIG_TRACING_BACKEND_RAM)
extern uint8_t ram_tracing[CONFIG_RAM_TRACING_BUFFER_SIZE];

static bool zt_check_and_stop_if_full(void)
{
	/* Scan backwards for the last non-zero byte to estimate fill level. */
	uint32_t used = 0U;
	for (int32_t i = (int32_t)CONFIG_RAM_TRACING_BUFFER_SIZE - 1; i >= 0; i--) {
		if (ram_tracing[i] != 0) {
			used = (uint32_t)(i + 1);
			break;
		}
	}

	uint32_t threshold = CONFIG_RAM_TRACING_BUFFER_SIZE -
		MIN(CONFIG_RAM_TRACING_BUFFER_SIZE / 100U, 512U);

	if (used >= threshold) {
		if (is_tracing_enabled()) {
			tracing_cmd_handle("disable", 7);
		}
		if (!zt_buf_full_warned) {
			zt_buf_full_warned = true;
			printk("zTracer: buffer full, tracing disabled\n");
		}
		return true;
	}
	return false;
}
#endif /* CONFIG_TRACING_BACKEND_RAM */

/* ── Monitor thread function ─────────────────────────────────────────────── */
static void zt_monitor_fn(void *p1, void *p2, void *p3)
{
	ARG_UNUSED(p1);
	ARG_UNUSED(p2);
	ARG_UNUSED(p3);

	/* Prime the delta-based cpu_load_metric_get() so the first real
	 * reading is valid. */
#if defined(CONFIG_CPU_LOAD_METRIC)
	for (int c = 0; c < ZT_NUM_CPUS; c++) {
		(void)cpu_load_metric_get(c);
	}

	/* Emit a synthetic 0% load at trace start.
	 * This anchors the CPU Load chart at t ≈ 0 s so the graph spans the
	 * full capture duration without a blank region at the left edge.
	 * The 0% value is intentional: no measurement has been taken yet. */
	for (int c = 0; c < ZT_NUM_CPUS; c++) {
		emit("perf_cpu_load", (uint32_t)c, 0U);
	}
#endif

	while (module_running) {
		k_sleep(K_MSEC(CONFIG_ZTRACER_PROBE_MOD_CPU_LOAD_INTERVAL_MS));

		/* ── Auto-stop when the buffer is full ───────────────────────
		 * Check before emitting any events this interval.
		 * If the buffer is full, stop tracing and exit the loop.
		 */
#if defined(CONFIG_TRACING_BACKEND_RAM)
		if (zt_check_and_stop_if_full()) {
			break;
		}
#endif

		/* ── Wall-clock elapsed time for accurate per-thread utilization
		 *
		 * k_cycle_get_64() reads the hardware system counter (e.g.
		 * CNTPCT_EL0 on ARM64, ~62.5 MHz on QEMU Cortex-A53) — true
		 * wall-clock elapsed time.  Using delta_wall as the denominator
		 * for utilisation gives correct results:
		 *   zt_monitor util = 470K / 62.5M = 0.75%  (correct)
		 *   idle util       = 63M  / 62.5M = ~100%  (correct: CPU is idle)
		 */
		uint64_t wall_now   = k_cycle_get_64();
		uint64_t delta_wall = (zt_wall_prev > 0U) ? (wall_now - zt_wall_prev) : 0U;
		zt_wall_prev = wall_now;

		/* ── Hardware config events (emitted every interval) ─────────── */
#ifdef CONFIG_MMU
		emit("perf_mmu_status", 1U, (uint32_t)CONFIG_MMU_PAGE_SIZE);
#else
		emit("perf_mmu_status", 0U, 0U);
#endif

#ifdef CONFIG_HW_STACK_PROTECTION
#  ifdef CONFIG_MMU
		emit("perf_guard_band",
		     (uint32_t)CONFIG_MMU_PAGE_SIZE,
		     (uint32_t)ZT_MAX_THREADS);
#  else
		/* No MMU — stack protection is MPU/PMP-based.
		 * Emit 0 for the guard size since MMU_PAGE_SIZE is not defined. */
		emit("perf_guard_band", 0U, (uint32_t)ZT_MAX_THREADS);
#  endif
#else
		emit("perf_guard_band", 0U, 0U);
#endif

		/* ── Thread discovery (snapshot, then process) ───────────────
		 *
		 * k_thread_foreach_unlocked() releases the thread-monitor
		 * spinlock while calling the callback, so trace events can be
		 * emitted safely from the callback.  We only copy thread ids
		 * in the callback; all table updates and event emissions happen
		 * after the iteration.
		 *
		 * This also fixes B9: the previous code used k_thread_foreach()
		 * which held the spinlock (with IRQs masked) while emitting
		 * synchronous UART events.
		 */
		zt_snapshot_count = 0U;
		k_thread_foreach_unlocked(zt_snapshot_cb, NULL);

		/* Retire threads that have exited (C2 fix) */
		zt_retire_exited_threads();

		/* Register any new threads found in the snapshot */
		for (uint32_t j = 0U; j < zt_snapshot_count; j++) {
			(void)zt_get_idx(zt_snapshot[j]);
		}

		/* ── 1. Per-CPU load ──────────────────────────────────────────── */
#if defined(CONFIG_CPU_LOAD_METRIC)
		for (int c = 0; c < ZT_NUM_CPUS; c++) {
			int load = cpu_load_metric_get(c);
			if (load >= 0) {
				emit("perf_cpu_load", (uint32_t)c, (uint32_t)load);
			}
		}
#endif

		/* ── 2. Per-CPU cycles (KCycles = cycles / ZT_CYCLES_SCALE) ─────── */
		for (int c = 0; c < ZT_NUM_CPUS; c++) {
			struct k_thread_runtime_stats cs;

			if (k_thread_runtime_stats_cpu_get(c, &cs) != 0) {
				continue;
			}

			/* Absolute KCycles — exec ≤ total preserved (same divisor). */
			emit("perf_cpu_exec",  (uint32_t)c,
			     (uint32_t)(cs.execution_cycles / ZT_CYCLES_SCALE));
			emit("perf_cpu_total", (uint32_t)c,
			     (uint32_t)(cs.total_cycles / ZT_CYCLES_SCALE));

			/* IPC placeholder — QEMU PMU registers are not accessible. */
			uint32_t fake_inst =
			     (uint32_t)((cs.execution_cycles / ZT_CYCLES_SCALE) * 12U / 10U);
			emit("perf_cpu_inst", (uint32_t)c, fake_inst);
		}

		/* ── 3. System-wide stats ─────────────────────────────────────── */
		struct k_thread_runtime_stats sys;
		uint64_t delta_total = 0U;

		if (k_thread_runtime_stats_all_get(&sys) == 0) {
			emit("perf_sys_exec",
			     (uint32_t)(sys.execution_cycles & 0xFFFFFFFFU),
			     (uint32_t)(sys.total_cycles     & 0xFFFFFFFFU));

			if (zt_init && sys.total_cycles > zt_sys_total_prev) {
				delta_total = sys.total_cycles - zt_sys_total_prev;
			}

			if (zt_init && delta_wall > 0U) {
				uint32_t util = (uint32_t)
					((delta_total * 100ULL) /
					 (delta_wall * (uint64_t)ZT_NUM_CPUS));
				emit("perf_sys_util", MIN(util, 100U), 0U);
			}

			zt_sys_exec_prev  = sys.execution_cycles;
			zt_sys_total_prev = sys.total_cycles;
			zt_init           = true;
		}

		/* ── 4. Per-thread stats ──────────────────────────────────────── */
		for (uint32_t i = 0U; i < ZT_MAX_THREADS; i++) {
			if (zt_tbl[i].state != ZT_SLOT_LIVE) {
				continue;
			}

			k_tid_t tid = zt_tbl[i].tid;

			/* Continuously broadcast mapping so Python always catches it */
			emit("perf_tid_map", i, (uint32_t)(uintptr_t)tid);
			zt_emit_thread_name(i, tid);

			/* Also re-emit priority, since late trace captures miss the discovery event */
			int prio = k_thread_priority_get(tid);
			emit("perf_thread_prio", i, (uint32_t)(int32_t)prio);

			/* A1: base.cpu only exists when SMP is enabled.
			 * On single-core builds, always use CPU 0. */
#ifdef CONFIG_SMP
			uint32_t cpu = (uint32_t)((struct k_thread *)tid)->base.cpu;
#else
			uint32_t cpu = 0U;
#endif

			emit("perf_thread_cpu", cpu, i);

#ifdef CONFIG_SMP
			if (zt_tbl[i].last_cpu != ZT_CPU_NONE &&
			    zt_tbl[i].last_cpu != cpu) {
				emit("perf_migration", cpu, i);
			}
#endif
			zt_tbl[i].last_cpu = cpu;

			struct k_thread_runtime_stats ts;
			if (k_thread_runtime_stats_get(tid, &ts) == 0) {
				emit("perf_thread_exec",
				     i,
				     (uint32_t)(ts.execution_cycles
						& 0xFFFFFFFFU));

				if (delta_wall > 0U) {
					uint64_t de = ts.execution_cycles
						      - zt_tbl[i].exec_prev;
					uint32_t util = (uint32_t)
						((de * 100ULL) / delta_wall);
					emit("perf_thread_util",
					     i, MIN(util, 100U));
				}

				zt_tbl[i].exec_prev = ts.execution_cycles;
			}

			/* A6: k_thread_stack_space_get() requires both
			 * CONFIG_INIT_STACKS and CONFIG_THREAD_STACK_INFO.
			 * The guard checks only INIT_STACKS in the original code,
			 * which causes a compile error when THREAD_STACK_INFO=n. */
#if defined(CONFIG_INIT_STACKS) && defined(CONFIG_THREAD_STACK_INFO)
			{
				size_t unused = 0U;
				if (k_thread_stack_space_get(tid, &unused) == 0) {
					uint32_t sz = (uint32_t)
						((struct k_thread *)tid)
						->stack_info.size;
					uint32_t used =
						(unused < sz)
						? (sz - (uint32_t)unused)
						: 0U;

					emit("perf_stack_alloc", i, sz);
					emit("perf_thread_stack", i, used);
				}
			}
#endif

#if defined(CONFIG_ZTRACER_FP_WALK)
			/* ── Periodic thread call stack sampling ─────────────────
			 * Skip the probe's own monitor thread (zt_tid).
			 * Skip threads that are currently running on any CPU (C1):
			 *   their saved callee_saved.x29/lr are stale while they run.
			 * Use validate-then-emit: walk into a local buffer, then
			 * check the run counter; emit only if the thread did not
			 * run during the walk.
			 */
			if (tid != zt_tid) {
				_zt_emit_thread_callstack(i, tid);
			}
#endif
		}

		/* ── 4b. Shadow table overflow diagnostic (ledger mode) ──────── */
#if defined(CONFIG_ZTRACER_HEAP_LEDGER)
		_zt_emit_shadow_ovf_if_needed();
#endif

		/* ── 5. System heap statistics ───────────────────────────────── */
		uint32_t heap_used_bytes = 0U;

#if defined(CONFIG_SYS_HEAP_RUNTIME_STATS) && (CONFIG_HEAP_MEM_POOL_SIZE > 0)
		{
			extern struct sys_heap _system_heap;
			struct sys_memory_stats heap;
			if (sys_heap_runtime_stats_get(&_system_heap, &heap) == 0) {
				heap_used_bytes =
					(uint32_t)(heap.allocated_bytes & 0xFFFFFFFFU);
				emit("perf_heap_alloc", 0U, heap_used_bytes);
				emit("perf_heap_free",  0U,
				     (uint32_t)(heap.free_bytes & 0xFFFFFFFFU));
			emit("perf_heap_max",   0U,
			     (uint32_t)(heap.max_allocated_bytes & 0xFFFFFFFFU));
				/* perf_heap_pool: arg0 = configured pool size (bytes), arg1 = 0.
				 * Emitted every interval so the visualiser always knows the
				 * exact pool size rather than estimating it from physical RAM. */
				emit("perf_heap_pool",
				     (uint32_t)CONFIG_HEAP_MEM_POOL_SIZE, 0U);
			}
		}
#endif

		/* ── 6. Memory slab statistics ───────────────────────────────── */
		uint32_t slab_used_bytes  = 0U;
		uint32_t slab_total_bytes = 0U;

		{
			uint32_t slab_idx = 0U;

			STRUCT_SECTION_FOREACH(k_mem_slab, slab) {
				uint32_t used  = k_mem_slab_num_used_get(slab);
				uint32_t free  = k_mem_slab_num_free_get(slab);
				uint32_t total = used + free;

				emit("perf_slab_used", slab_idx, used);
				emit("perf_slab_free", slab_idx, free);
#if defined(CONFIG_MEM_SLAB_TRACE_MAX_UTILIZATION)
				emit("perf_slab_max",  slab_idx,
				     k_mem_slab_max_used_get(slab));
#endif
				/* perf_slab_info: arg0 = slab_idx, arg1 = num_blocks (total capacity).
				 * Emits the exact block count per slab so the visualiser can
				 * show per-slab capacity. */
				emit("perf_slab_info", slab_idx, total);

				/* B12: use the real block size from the slab struct
				 * instead of the previous hard-coded value of 64. */
				uint32_t blksz = (uint32_t)slab->info.block_size;
				slab_used_bytes  += used  * blksz;
				slab_total_bytes += total * blksz;
				slab_idx++;
			}
		}

		/* ── 7. Overall dynamic RAM usage ────────────────────────────── */
		{
			uint32_t dynamic_used = heap_used_bytes + slab_used_bytes;
			emit("perf_ram_used",  dynamic_used, heap_used_bytes);
			emit("perf_ram_total",
			     (uint32_t)CONFIG_HEAP_MEM_POOL_SIZE,
			     slab_total_bytes);
		}

#if DT_HAS_CHOSEN(zephyr_sram)
		{
			uint32_t total_phys_ram = DT_REG_SIZE(DT_CHOSEN(zephyr_sram));
			uint32_t static_ram_used;

#ifdef CONFIG_XIP
			static_ram_used = (uint32_t)((uintptr_t)_end - (uintptr_t)_image_ram_start);
#else
			static_ram_used = (uint32_t)((uintptr_t)_end - (uintptr_t)__text_region_start);
#endif
			uint32_t static_ram_free = (total_phys_ram > static_ram_used)
						   ? (total_phys_ram - static_ram_used) : 0U;
			emit("perf_phys_ram", static_ram_used, static_ram_free);
		}
#endif

#if DT_HAS_CHOSEN(zephyr_flash)
		{
			uint32_t total_rom   = DT_REG_SIZE(DT_CHOSEN(zephyr_flash));
			uint32_t binary_size = (uint32_t)(__rodata_region_end - __text_region_start);

#ifdef CONFIG_XIP
			uint32_t flash_used = binary_size;
			uint32_t flash_free = (total_rom > flash_used)
					      ? (total_rom - flash_used) : 0U;
			emit("perf_rom_used",        flash_used,  flash_free);
#else
			emit("perf_rom_phys",  0U,          total_rom);
			emit("perf_rom_image", binary_size, total_rom);
#endif
		}
#endif

		/* ── 8. Virtual/Physical Address Space info ──────────────── */
		/* A2: CONFIG_KERNEL_VM_SIZE is only defined when
		 * CONFIG_KERNEL_VM_SUPPORT=y (kernel/Kconfig.vm:12-99).
		 * Fall back to the physical SRAM size on non-MMU targets. */
		{
#if defined(CONFIG_KERNEL_VM_SIZE)
			uint32_t vas_size = (uint32_t)CONFIG_KERNEL_VM_SIZE;
#else
			uint32_t vas_size = (uint32_t)CONFIG_SRAM_SIZE * 1024U;
#endif
			uint32_t pas_size = (uint32_t)CONFIG_SRAM_SIZE * 1024U;
			emit("perf_vas_pas", vas_size, pas_size);
		}

		/* ── 9. Demand paging statistics (if enabled) ────────────── */
		/* k_mem_paging_stats_get() is only compiled when
		 * CONFIG_DEMAND_PAGING_STATS=y.  Guard on _STATS, not DEMAND_PAGING.
		 * Members pagefaults.cnt and eviction.dirty/clean confirmed present
		 * in this Zephyr version (see demand_paging.h). */
#if defined(CONFIG_DEMAND_PAGING_STATS)
		{
			struct k_mem_paging_stats_t pg_stats;

			k_mem_paging_stats_get(&pg_stats);

			emit("perf_page_faults",
			     (uint32_t)(pg_stats.pagefaults.cnt & 0xFFFFFFFFU),
			     0U);
			emit("perf_page_evict",
			     (uint32_t)(pg_stats.eviction.dirty & 0xFFFFFFFFU),
			     (uint32_t)(pg_stats.eviction.clean & 0xFFFFFFFFU));
#if defined(CONFIG_MMU_PAGE_SIZE)
			{
				uint32_t total_frames =
					((uint32_t)CONFIG_SRAM_SIZE * 1024U) /
					(uint32_t)CONFIG_MMU_PAGE_SIZE;
				emit("perf_page_frames", total_frames,
				     (uint32_t)CONFIG_MMU_PAGE_SIZE);
			}
#else
			emit("perf_page_frames", 0U, 0U);
#endif
		}
#else
		/* Demand paging disabled — emit zeros so dashboard knows */
		emit("perf_page_faults",  0U, 0U);
		emit("perf_page_evict",   0U, 0U);
		emit("perf_page_frames",  0U, 0U);
#endif

	}
}

/* ═══════════════════════════════════════════════════════════════════════════
 * Public API
 * ═══════════════════════════════════════════════════════════════════════════
 */

int ztracer_probe_mod_init(void)
{
	module_running    = false;
	zt_tid            = NULL;
	zt_init           = false;
	zt_sys_exec_prev  = 0U;
	zt_sys_total_prev = 0U;
	zt_wall_prev      = 0U;
	zt_tbl_overflow_warned = false;
	zt_buf_full_warned     = false;
	zt_snapshot_count      = 0U;
	memset(zt_tbl, 0, sizeof(zt_tbl));
	return 0;
}

int ztracer_probe_mod_start(void)
{
	if (module_running) {
		return -EALREADY;
	}

	module_running = true;

	zt_tid = k_thread_create(
		&zt_tcb,
		zt_stack,
		K_THREAD_STACK_SIZEOF(zt_stack),
		zt_monitor_fn,
		NULL, NULL, NULL,
		CONFIG_ZTRACER_PROBE_MOD_CPU_LOAD_MONITOR_PRIO,
		0,
		K_NO_WAIT);
	k_thread_name_set(zt_tid, "zt_monitor");

	return 0;
}

void ztracer_probe_mod_stop(void)
{
	if (!module_running) {
		return;
	}

	module_running = false;

	if (zt_tid != NULL) {
		k_thread_join(&zt_tcb, K_MSEC(500));
		zt_tid = NULL;
	}
}

int ztracer_probe_mod_set_load_threshold(uint32_t threshold_x10,
				     ztracer_probe_mod_threshold_cb_t cb)
{
	ARG_UNUSED(threshold_x10);
	ARG_UNUSED(cb);
	return 0;
}

/* ═══════════════════════════════════════════════════════════════════════════
 * Per-thread heap tracking — GCC/LD --wrap approach
 *
 * Intercepts k_malloc / k_free / k_realloc at link time.
 * Zero Zephyr source changes required.
 *
 * Only compiled when CONFIG_ZTRACER_HEAP_PROFILE=y
 * (= ZTRACER_FP_WALK && HEAP_MEM_POOL_SIZE > 0).
 * ═══════════════════════════════════════════════════════════════════════════
 */
#if defined(CONFIG_ZTRACER_HEAP_PROFILE)

extern void *__real_k_malloc(size_t size);
extern void  __real_k_free(void *ptr);
extern void *__real_k_realloc(void *ptr, size_t size);

/* ── Allocation sequence counter ────────────────────────────────────────────
 * Monotonically increasing ID assigned to each k_malloc call.
 * Used to link perf_heap_alloc_seq + perf_heap_cs events to the
 * corresponding perf_heap_tid_alloc event on the host side.
 * 24-bit range (packed into upper bits of perf_heap_cs arg0).
 */
#include <zephyr/sys/atomic.h>
static atomic_t _zt_alloc_seq;

/* Emit call stack frames for the current allocation.
 *
 * Frame 0: walk the FP chain from __builtin_frame_address(0).
 * Frames 1..N: continue up the chain.
 *
 * Event format: perf_heap_cs(arg0, arg1)
 *   arg0 = (seq & 0x00FFFFFF) | (depth << 24)
 *   arg1 = PC address (lower 32 bits of LR)
 *
 * __noinline ensures _zt_emit_callstack has its own stack frame so that
 * __builtin_frame_address(0) reliably gives _zt_emit_callstack's FP.
 *
 * C3: skip the walk in ISR context.  The ISR stack is not the current
 * thread's stack, so the bounds check would reject every frame anyway,
 * but the explicit check avoids the overhead.
 */
static __noinline void _zt_emit_callstack(uint32_t seq)
{
	/* C3: skip in ISR context */
	if (k_is_in_isr()) {
		return;
	}

	zt_fpword_t *fp = ZT_FP_SELF();

	if (fp != NULL) { fp = ZT_FP_NEXT(fp); }

	const zt_fpword_t *last_fp = NULL;

	for (uint32_t d = 0U; d < ZT_CALLSTACK_DEPTH && fp != NULL; d++) {
		if (!zt_fp_valid(fp)) {
			break;
		}
		if (!zt_fp_increasing(fp, last_fp)) {
			break;
		}
		uintptr_t lr = ZT_FP_LR(fp);
		if (!zt_lr_valid(lr)) {
			break;
		}
		if (!zt_ra_in_text(lr)) {
			break;
		}
		sys_trace_named_event("perf_heap_cs",
			(seq & 0x00FFFFFFU) | (d << 24),
			(uint32_t)lr);
		last_fp = fp;
		fp = ZT_FP_NEXT(fp);
	}
}

/* Returns true when it is safe and meaningful to emit heap tracking events. */
static inline bool _zt_heap_track_active(void)
{
	return module_running && (zt_tid == NULL || k_current_get() != zt_tid);
}

/* ── Shadow table: ptr_lo32 → size ──────────────────────────────────────────
 * Stores the allocation size so that the free event can carry it.
 * 256 slots × 8 bytes = 2 KB RAM overhead.
 * ISR-safe via k_spinlock.
 *
 * 64 slots was too small: with heap profiling active the table filled within
 * a few seconds and free-size attribution became incomplete.  256 covers the
 * typical live-allocation count on Balsam APSS without significant RAM cost.
 */
/* Sentinel: seq value returned when a free has no matching shadow entry. */
#define ZT_SEQ_NONE          0x00FFFFFFU

#define ZT_HEAP_SHADOW_SIZE  256U

static struct {
	uint32_t ptr;   /* user pointer lo32 (0 = free slot) */
	uint32_t size;  /* requested size in bytes            */
#if defined(CONFIG_ZTRACER_HEAP_LEDGER)
	uint32_t seq;   /* alloc sequence number (24-bit)     */
#endif
} _zt_heap_shadow[ZT_HEAP_SHADOW_SIZE];

static struct k_spinlock _zt_heap_lock;

#if defined(CONFIG_ZTRACER_HEAP_LEDGER)
/* Overflow counter — incremented under _zt_heap_lock. */
static uint32_t _zt_shadow_overflow;
static uint32_t _zt_shadow_overflow_last_emitted;
#else
static bool _zt_shadow_overflow_warned;
#endif

static void _zt_shadow_store(uint32_t ptr_lo32, uint32_t sz
#if defined(CONFIG_ZTRACER_HEAP_LEDGER)
			      , uint32_t seq
#endif
			      )
{
	k_spinlock_key_t key = k_spin_lock(&_zt_heap_lock);
	bool stored = false;
	for (uint32_t i = 0U; i < ZT_HEAP_SHADOW_SIZE; i++) {
		if (_zt_heap_shadow[i].ptr == 0U) {
			_zt_heap_shadow[i].ptr  = ptr_lo32;
			_zt_heap_shadow[i].size = sz;
#if defined(CONFIG_ZTRACER_HEAP_LEDGER)
			_zt_heap_shadow[i].seq  = seq;
#endif
			stored = true;
			break;
		}
	}
#if defined(CONFIG_ZTRACER_HEAP_LEDGER)
	if (!stored) {
		_zt_shadow_overflow++;
	}
#endif
	k_spin_unlock(&_zt_heap_lock, key);

#if !defined(CONFIG_ZTRACER_HEAP_LEDGER)
	if (!stored && !_zt_shadow_overflow_warned) {
		_zt_shadow_overflow_warned = true;
		printk("zTracer: heap shadow table full (%u slots). "
		       "Free-size attribution will be incomplete.\n",
		       ZT_HEAP_SHADOW_SIZE);
	}
#endif
}

static uint32_t _zt_shadow_pop(uint32_t ptr_lo32
#if defined(CONFIG_ZTRACER_HEAP_LEDGER)
			       , uint32_t *out_seq
#endif
			       )
{
	uint32_t sz = 0U;
#if defined(CONFIG_ZTRACER_HEAP_LEDGER)
	uint32_t seq = ZT_SEQ_NONE;
#endif
	k_spinlock_key_t key = k_spin_lock(&_zt_heap_lock);
	for (uint32_t i = 0U; i < ZT_HEAP_SHADOW_SIZE; i++) {
		if (_zt_heap_shadow[i].ptr == ptr_lo32) {
			sz = _zt_heap_shadow[i].size;
#if defined(CONFIG_ZTRACER_HEAP_LEDGER)
			seq = _zt_heap_shadow[i].seq;
			_zt_heap_shadow[i].seq  = 0U;
#endif
			_zt_heap_shadow[i].ptr  = 0U;
			_zt_heap_shadow[i].size = 0U;
			break;
		}
	}
	k_spin_unlock(&_zt_heap_lock, key);
#if defined(CONFIG_ZTRACER_HEAP_LEDGER)
	if (out_seq != NULL) {
		*out_seq = seq;
	}
#endif
	return sz;
}

/* Emit perf_heap_shadow_o if the overflow counter has changed.
 * Called once per monitor interval (ledger mode only).
 * Zero cost when no overflow has occurred.
 */
#if defined(CONFIG_ZTRACER_HEAP_LEDGER)
static void _zt_emit_shadow_ovf_if_needed(void)
{
	k_spinlock_key_t key = k_spin_lock(&_zt_heap_lock);
	uint32_t current = _zt_shadow_overflow;
	k_spin_unlock(&_zt_heap_lock, key);

	if (current != _zt_shadow_overflow_last_emitted) {
		sys_trace_named_event("perf_heap_shadow_o",
			current, ZT_HEAP_SHADOW_SIZE);
		_zt_shadow_overflow_last_emitted = current;
	}
}
#endif /* CONFIG_ZTRACER_HEAP_LEDGER */

void *__wrap_k_malloc(size_t size)
{
	void *ptr = __real_k_malloc(size);

	if (ptr != NULL && _zt_heap_track_active()) {
		uint32_t ptr_lo32 = (uint32_t)(uintptr_t)ptr;
		uint32_t seq = (uint32_t)atomic_inc(&_zt_alloc_seq) & 0x00FFFFFFU;

#if defined(CONFIG_ZTRACER_HEAP_LEDGER)
		_zt_shadow_store(ptr_lo32, (uint32_t)size, seq);
#else
		_zt_shadow_store(ptr_lo32, (uint32_t)size);
#endif

		sys_trace_named_event("perf_heap_tid_alloc",
			(uint32_t)(uintptr_t)k_current_get(),
			(uint32_t)size);
		sys_trace_named_event("perf_heap_alloc_seq", seq, ptr_lo32);

#if defined(CONFIG_ZTRACER_HEAP_LEDGER)
		sys_trace_named_event("perf_heap_alloc_sz",  seq, (uint32_t)size);
		sys_trace_named_event("perf_heap_alloc_tid", seq,
			(uint32_t)(uintptr_t)k_current_get());
#endif

		_zt_emit_callstack(seq);
	}
	return ptr;
}

void __wrap_k_free(void *ptr)
{
	if (ptr != NULL && _zt_heap_track_active()) {
#if defined(CONFIG_ZTRACER_HEAP_LEDGER)
		uint32_t seq = ZT_SEQ_NONE;
		uint32_t sz  = _zt_shadow_pop((uint32_t)(uintptr_t)ptr, &seq);
#else
		uint32_t sz = _zt_shadow_pop((uint32_t)(uintptr_t)ptr);
#endif
		sys_trace_named_event("perf_heap_tid_free",
			(uint32_t)(uintptr_t)k_current_get(),
			sz);
#if defined(CONFIG_ZTRACER_HEAP_LEDGER)
		/* perf_heap_free_ev: exact ownership pairing.
		 * arg0 = (seq & 0x00FFFFFF) | (0 << 24)  (flag 0 = plain k_free)
		 * arg1 = PC of the direct caller of k_free (free-site attribution).
		 */
		sys_trace_named_event("perf_heap_free_ev",
			(seq & 0x00FFFFFFU),
			(uint32_t)(uintptr_t)__builtin_return_address(0));
#endif
	}
	__real_k_free(ptr);
}

void *__wrap_k_realloc(void *ptr, size_t size)
{
	void *new_ptr = __real_k_realloc(ptr, size);

	if (ptr != NULL && size != 0U && _zt_heap_track_active()) {
#if defined(CONFIG_ZTRACER_HEAP_LEDGER)
		uint32_t old_seq = ZT_SEQ_NONE;
		uint32_t old_sz  = _zt_shadow_pop((uint32_t)(uintptr_t)ptr, &old_seq);
#else
		uint32_t old_sz = _zt_shadow_pop((uint32_t)(uintptr_t)ptr);
#endif
		sys_trace_named_event("perf_heap_tid_free",
			(uint32_t)(uintptr_t)k_current_get(),
			old_sz);
#if defined(CONFIG_ZTRACER_HEAP_LEDGER)
		/* perf_heap_free_ev for the realloc-induced release.
		 * flag 1 = realloc-induced free. */
		sys_trace_named_event("perf_heap_free_ev",
			(old_seq & 0x00FFFFFFU) | (1U << 24),
			(uint32_t)(uintptr_t)__builtin_return_address(0));
#endif
		if (new_ptr != NULL) {
			uint32_t new_seq = (uint32_t)atomic_inc(&_zt_alloc_seq)
					   & 0x00FFFFFFU;
#if defined(CONFIG_ZTRACER_HEAP_LEDGER)
			_zt_shadow_store((uint32_t)(uintptr_t)new_ptr,
					 (uint32_t)size, new_seq);
#else
			_zt_shadow_store((uint32_t)(uintptr_t)new_ptr, (uint32_t)size);
#endif
			sys_trace_named_event("perf_heap_tid_alloc",
				(uint32_t)(uintptr_t)k_current_get(),
				(uint32_t)size);
			sys_trace_named_event("perf_heap_alloc_seq",
				new_seq, (uint32_t)(uintptr_t)new_ptr);
#if defined(CONFIG_ZTRACER_HEAP_LEDGER)
			sys_trace_named_event("perf_heap_alloc_sz",
				new_seq, (uint32_t)size);
			sys_trace_named_event("perf_heap_alloc_tid",
				new_seq, (uint32_t)(uintptr_t)k_current_get());
#endif
		}
	}
	return new_ptr;
}

#endif /* CONFIG_ZTRACER_HEAP_PROFILE */

/* ═══════════════════════════════════════════════════════════════════════════
 * Periodic thread call stack sampling
 *
 * Samples the call stack of every active thread at each probe interval.
 *
 * C1 safety: skip threads that are currently running on any CPU.
 *   While a thread runs, its saved callee_saved.x29/lr are stale (they
 *   describe where it was last switched out, not where it is now).
 *   Reading the stack while it is being modified can produce garbage frames
 *   or, on SMP, a data abort.
 *
 * Validate-then-emit: walk into a local buffer, then check the run counter.
 *   If the thread ran during the walk, discard the frames for this interval.
 *   This avoids emitting inconsistent data without skipping the thread
 *   entirely on every interval.
 *
 * Event format: perf_cs_thread(arg0, arg1)
 *   arg0 = (thread_idx & 0xFFFF) | (depth << 16)
 *   arg1 = PC address (lower 32 bits of LR)
 * ═══════════════════════════════════════════════════════════════════════════
 */
#if defined(CONFIG_ZTRACER_FP_WALK)

/* Returns true if tid is currently running on any CPU. */
static bool _zt_thread_is_running(k_tid_t tid)
{
#ifdef CONFIG_SMP
	for (int c = 0; c < CONFIG_MP_MAX_NUM_CPUS; c++) {
		if (_kernel.cpus[c].current == (struct k_thread *)tid) {
			return true;
		}
	}
	return false;
#else
	/* On single-core, the only running thread is the current one.
	 * zt_monitor_fn already skips itself (tid != zt_tid check). */
	return (k_current_get() == tid);
#endif
}

static void _zt_emit_thread_callstack(uint32_t thread_idx, k_tid_t tid)
{
	struct k_thread *t = (struct k_thread *)tid;

	/* C1: skip threads that are currently running on any CPU. */
	if (_zt_thread_is_running(tid)) {
		return;
	}

	/* Read the run counter before the walk. */
	struct k_thread_runtime_stats ts_before;
	bool have_stats = (k_thread_runtime_stats_get(tid, &ts_before) == 0);

	/* Frame 0: LR saved at context switch = where thread was preempted.
	 * callee_saved.lr exists on ARM64 always, and on AArch32 when
	 * CONFIG_USE_SWITCH=y (which is set on Balsam 32-bit).
	 */
#if defined(CONFIG_ARM64) || defined(CONFIG_USE_SWITCH)
	uintptr_t lr0 = (uintptr_t)t->callee_saved.lr;
	bool lr0_valid = zt_lr_valid(lr0) && zt_ra_in_text(lr0);
#else
	bool lr0_valid = false;
	uintptr_t lr0 = 0U;
#endif

	/* Frames 1..N: walk FP chain from the saved frame pointer.
	 * Collect into a local buffer; emit only after the counter check.
	 */
	uintptr_t frame_buf[ZT_CALLSTACK_DEPTH];
	uint32_t  frame_count = 0U;

	zt_fpword_t *fp = ZT_TCB_FP(t);
	const zt_fpword_t *last_fp = NULL;

	for (uint32_t d = 1U; d < ZT_CALLSTACK_DEPTH && fp != NULL; d++) {
		if (!zt_fp_valid(fp)) {
			break;
		}
		if (!zt_fp_in_stack(fp, t)) {
			break;
		}
		if (!zt_fp_increasing(fp, last_fp)) {
			break;
		}
		uintptr_t lr = ZT_FP_LR(fp);
		if (!zt_lr_valid(lr)) {
			break;
		}
		if (!zt_ra_in_text(lr)) {
			break;
		}
		frame_buf[frame_count++] = lr;
		last_fp = fp;
		fp = ZT_FP_NEXT(fp);
	}

	/* Validate: check that the thread did not run during the walk.
	 * If it ran, its stack may have changed; discard the frames. */
	if (have_stats) {
		struct k_thread_runtime_stats ts_after;
		if (k_thread_runtime_stats_get(tid, &ts_after) == 0) {
			if (ts_after.execution_cycles != ts_before.execution_cycles) {
				/* Thread ran during the walk; frames are stale. */
				return;
			}
		}
	}

	/* Emit frame 0 */
	if (lr0_valid) {
		sys_trace_named_event("perf_cs_thread",
			(thread_idx & 0xFFFFU) | (0U << 16),
			(uint32_t)lr0);
	}

	/* Emit frames 1..N from the buffer */
	for (uint32_t d = 0U; d < frame_count; d++) {
		sys_trace_named_event("perf_cs_thread",
			(thread_idx & 0xFFFFU) | ((d + 1U) << 16),
			(uint32_t)frame_buf[d]);
	}
}

#endif /* CONFIG_ZTRACER_FP_WALK */

/* ═══════════════════════════════════════════════════════════════════════════
 * SYS_INIT auto-start — zero dependency on main application
 *
 * Registers the probe to start automatically during the APPLICATION init level.
 * This guarantees the probe will monitor any application just by being linked.
 *
 * Boot gate (B2):
 *   Two modes are selected by CONFIG_ZTRACER_BOOT_TIME_ENABLE:
 *
 *   BOOT_TIME_ENABLE=n (default):
 *     When the RAM tracing backend is selected, tracing is disabled at boot
 *     (APPLICATION/1) so the buffer stays empty until the user runs
 *     trace_start.  This SYS_INIT runs at APPLICATION/CONFIG_APPLICATION_INIT_PRIORITY,
 *     which is typically higher than 1, so the gate fires before the probe
 *     starts.
 *
 *   BOOT_TIME_ENABLE=y:
 *     The boot gate is skipped.  Tracing runs from APPLICATION/0 and events
 *     are written into the RAM buffer immediately.  The buffer fills in ~2.7 s
 *     at full event rate.  Use dump_traces to retrieve the capture.
 *     trace_start / trace_stop still work normally.
 *
 *   When the RAM backend is not selected (e.g. UART backend), there is no
 *   buffer to protect, so the gate is not needed and tracing runs from boot.
 *
 *   The gate was previously in ztracer_shell_dump.c, which meant it was only
 *   active when CONFIG_SHELL=y.  Moving it here ensures it also works when
 *   the shell is disabled.
 * ═══════════════════════════════════════════════════════════════════════════
 */
#if defined(CONFIG_ZTRACER_PROBE_MOD_ENABLED)

/* Boot gate: disable tracing immediately after tracing_init (APPLICATION/0).
 * Skipped when CONFIG_ZTRACER_BOOT_TIME_ENABLE=y so tracing runs from boot. */
#if defined(CONFIG_TRACING_BACKEND_RAM) && !defined(CONFIG_ZTRACER_BOOT_TIME_ENABLE)
static int _ztp_boot_gate_init(void)
{
	tracing_cmd_handle("disable", 7);
	return 0;
}
SYS_INIT(_ztp_boot_gate_init, APPLICATION, 1);
#endif /* CONFIG_TRACING_BACKEND_RAM && !CONFIG_ZTRACER_BOOT_TIME_ENABLE */

static int _ztp_sys_init(void)
{
	ztracer_probe_mod_init();
#if defined(CONFIG_ZTRACER_BOOT_TIME_ENABLE)
	printk("zTracer: boot-time capture enabled — tracing from boot\n");
#endif
	return ztracer_probe_mod_start();
}

SYS_INIT(_ztp_sys_init, APPLICATION, CONFIG_APPLICATION_INIT_PRIORITY);

#endif /* CONFIG_ZTRACER_PROBE_MOD_ENABLED */
