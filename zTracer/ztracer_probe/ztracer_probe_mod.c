/*
 * SPDX-License-Identifier: Apache-2.0
 *
 * @file ztracer_probe_mod.c
 * @brief System-wide CPU load, thread, and memory monitor
 *
 * Author  : Aman Yadav <amanyada@qti.qualcomm.com>
 * GitHub  : https://github.com/amanyada
 * Org     : Qualcomm Inc.
 *
 * ── Architecture ────────────────────────────────────────────────────────────
 *
 * The zTracer Probe Module operates as a passive background observer.
 * It has zero dependency on any application module and discovers all active
 * threads dynamically using k_thread_foreach_unlocked(). No thread
 * registration is required.
 *
 * ── Events Emitted ──────────────────────────────────────────────────────────
 *
 * Core CPU & Thread Metrics:
 *   - perf_cpu_load     : Per-CPU utilization percentage
 *   - perf_thread_cpu   : Core assignment per thread
 *   - perf_migration    : Cross-core thread migrations
 *   - perf_thread_prio  : Thread base priority
 *   - perf_thread_util  : Thread CPU utilization percentage
 *   - perf_thread_stack : High-watermark stack usage (requires CONFIG_INIT_STACKS)
 *
 * Raw Execution Cycles:
 *   - perf_thread_exec  : Thread execution cycles
 *   - perf_cpu_exec     : Per-CPU execution cycles
 *   - perf_cpu_total    : Per-CPU total cycles
 *   - perf_sys_exec     : System-wide execution cycles
 *   - perf_sys_util     : System-wide active utilization percentage
 *
 * Memory Statistics:
 *   - perf_heap_*       : System heap allocation state (requires CONFIG_SYS_HEAP_RUNTIME_STATS)
 *   - perf_slab_*       : Per-slab memory state (requires CONFIG_MEM_SLAB_TRACE_MAX_UTILIZATION)
 *   - perf_ram_*        : Overall dynamic RAM utilization
 *
 * The module runs fully autonomously, starting itself during system boot
 * via Zephyr's SYS_INIT mechanism.
 */

#include "ztracer_probe_mod.h"

#include <zephyr/kernel.h>
#include <zephyr/kernel_structs.h>   /* thread->base.cpu, thread->stack_info */
#include <zephyr/devicetree.h>       /* Physical RAM */
#include <zephyr/linker/linker-defs.h> /* _end, _image_ram_start, __text_region_start */
#include <zephyr/sys/cpu_load.h>     /* cpu_load_metric_get()                */
#include <zephyr/sys/sys_heap.h>     /* sys_heap_runtime_stats_get()         */
#include <zephyr/sys/printk.h>       /* k_thread_name_get() declaration path */
#include <zephyr/tracing/tracing.h>
#include <zephyr/init.h>
#include <string.h>
#include <errno.h>
#if defined(CONFIG_DEMAND_PAGING)
#include <zephyr/kernel/mm/demand_paging.h>
#endif

/* ── Emit helper ─────────────────────────────────────────────────────────── */
/*
 * ZT_EMIT — safe wrapper around sys_trace_named_event.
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
#define ZT_EMIT(name, a0, a1)                                                  \
	do {                                                                   \
		BUILD_ASSERT(sizeof(name) <= 20,                               \
			"CTF named_event name must be <= 19 chars + NUL: "    \
			name);                                                 \
		sys_trace_named_event((name), (a0), (a1));                     \
	} while (0)

static inline void emit(const char *n, uint32_t a0, uint32_t a1)
{
	sys_trace_named_event(n, a0, a1);
}

/* ── Robust thread-name emission ────────────────────────────────────────────
 *
 * Problem:
 *   Parser historically resolved idx -> name by joining:
 *     perf_tid_map(idx, tid) + native scheduler event(thread_id, name)
 *
 *   That is race-prone: if a thread is discovered by zTracer but does not
 *   switch/schedule inside the recorded trace window, the native name event is
 *   absent.  Then parser falls back to "thread_<idx>".  Example: main may sleep
 *   forever and only appear very late or not at all.
 *
 * Fix:
 *   Emit the thread name directly from the probe as compact 4-byte chunks.
 *   This keeps event names short (avoids named_event string truncation) and
 *   makes name resolution independent of native scheduler events.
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
#define ZT_MAX_THREADS     50U   /* max threads tracked per boot */
#define ZT_CPU_NONE        0xFFU /* sentinel: CPU not yet observed */

/* ── Call stack depth ────────────────────────────────────────────────────────
 * Number of ARM64 FP chain frames captured per allocation (heap profiler)
 * and per thread per interval (thread call stack sampling).
 * Frame 0 = direct caller / LR at context switch.
 * Frames 1..N = callers up the stack.
 * Each extra frame adds one perf_heap_cs / perf_cs_thread CTF event.
 * Increase for deeper call chains; decrease to reduce UART bandwidth.
 */
#define ZT_CALLSTACK_DEPTH 8U

/* Slot state: retired slots are never reused, so per-thread metrics
 * never get merged onto a single timeline row after a thread exits and
 * a new one is created. */
#define ZT_SLOT_FREE       0U    /* never used */
#define ZT_SLOT_LIVE       1U    /* thread is alive */
#define ZT_SLOT_RETIRED    2U    /* thread has exited; slot is never reused */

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
static uint64_t zt_wall_prev;   /* wall-clock timestamp at last interval (k_cycle_get_64) */

/* Emit cycles / ZT_CYCLES_SCALE (KCycles) to fit uint32_t (~19h wrap at 4GHz).
 * Viewer recovers trace-window cycles as (last - first) * ZT_CYCLES_SCALE. */
#define ZT_CYCLES_SCALE 1000U

/* ── Module state ────────────────────────────────────────────────────────── */
static volatile bool module_running;

/* ── Monitor thread ──────────────────────────────────────────────────────── */
/*
 * Use the Kconfig-controlled stack size.
 *
 * Important:
 *   This used to be hardcoded to 1024 bytes even though
 *   CONFIG_ZTRACER_PROBE_MOD_STACK_SIZE existed and prj.conf set it to 2048.
 *   After adding direct thread-name emission and more memory/MMU events, the
 *   monitor thread needs the configured stack headroom.  A too-small stack can
 *   crash the probe early, resulting in zero-byte / empty trace captures.
 */
K_THREAD_STACK_DEFINE(zt_stack, CONFIG_ZTRACER_PROBE_MOD_STACK_SIZE);
static struct k_thread zt_tcb;
static k_tid_t         zt_tid;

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

/* ── Thread snapshot ──────────────────────────────────────────────────────
 * k_thread_foreach_unlocked() releases the thread-monitor spinlock while
 * calling the callback, so trace events can be emitted safely.  However,
 * the callback must not modify the thread table while the iteration is in
 * progress (the list can change between callbacks).  The callback only
 * copies thread ids into a local snapshot array; all table updates and
 * event emissions happen after the iteration completes.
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

/* ── Retire threads that have exited ─────────────────────────────────────────
 * Called after each snapshot.  Any live slot whose tid is not in the
 * snapshot is retired.  Retired slots are never reused.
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

/* ── Investigation 1 Fix (OBSOLETE — kept for reference, DO NOT enable) ─────
 *
 * Hypothesis (Investigation 1): The async tracing background thread
 * ("tracing_thread") is created at K_LOWEST_APPLICATION_THREAD_PRIO (14).
 * High-frequency application threads at priority 5 (cam_capture, cam_isp,
 * aud_decoder) were hypothesised to starve the tracing thread, causing the
 * 4096-byte ring buffer to overflow and silently drop perf_tid_map events.
 *
 * Fix attempted: Boost "tracing_thread" to priority 2 at probe startup so it
 * drains the ring buffer before any application thread can overflow it.
 *
 * Result: CONFIRMED OBSOLETE.  After rebuilding and capturing a new trace,
 * aud_mixer and cam_encoder thread names were still unresolved in the Heap
 * Profiler.  Direct analysis of trace.txt showed that perf_tid_map events
 * (109 occurrences) and native scheduler events (aud_mixer: 2816,
 * cam_encoder: 2424) are BOTH fully present in the file — no events are
 * dropped.  The root cause is a host-side name resolution path mismatch
 * (Investigation 2), not firmware-side buffer overflow.
 *
 * This code is preserved here for reference only.  Do NOT re-enable without
 * first confirming that Investigation 2 fix (line_tokenizer.py retroactive
 * heap TID resolution) does not resolve the issue.
 *
 * To re-enable: uncomment the #if 0 / #endif block below and add the call
 * to ztracer_probe_mod_start() (see the corresponding commented block there).
 */
#if 0
#ifdef CONFIG_TRACING_ASYNC
static void _zt_boost_tracing_thread_cb(struct k_thread *thread, void *user_data)
{
	ARG_UNUSED(user_data);
	const char *name = k_thread_name_get(thread);

	if (name != NULL && strcmp(name, "tracing_thread") == 0) {
		/* Boost the async drain thread above all application threads
		 * so it empties the ring buffer before any app thread can
		 * overflow it.  Priority 2 is above all app threads (prio 3+)
		 * but below the probe monitor thread (prio 3 by default). */
		k_thread_priority_set((k_tid_t)thread, 2);
	}
}
#endif /* CONFIG_TRACING_ASYNC */
#endif /* 0 — Investigation 1 fix, OBSOLETE */

/* ── Forward declarations ────────────────────────────────────────────────── */
#if defined(CONFIG_FRAME_POINTER)
static void _zt_emit_thread_callstack(uint32_t thread_idx, k_tid_t tid);
static void _zt_emit_shadow_ovf_if_needed(void);
#endif

/* ── Monitor thread function ─────────────────────────────────────────────── */
static void zt_monitor_fn(void *p1, void *p2, void *p3)
{
	ARG_UNUSED(p1);
	ARG_UNUSED(p2);
	ARG_UNUSED(p3);

	/* Delay all trace emission until the system, UART tracing backend, and
	 * application threads are fully up.
	 *
	 * This is important with CONFIG_TRACING_SYNC=y because sys_trace_named_event()
	 * writes synchronously to the UART backend.  Emitting many perf_* events from
	 * SYS_INIT/startup context is fragile and can produce empty/zero-byte captures
	 * on some boot configurations (observed when CONFIG_USERSPACE=n changes boot
	 * timing).  The monitor loop already performs k_thread_foreach() every sample,
	 * so startup-time discovery is not required.
	 */
	//if (CONFIG_ZTRACER_PROBE_MOD_WARMUP_MS > 0) {
	//	k_sleep(K_MSEC(CONFIG_ZTRACER_PROBE_MOD_WARMUP_MS));
	//}

	for (int c = 0; c < CONFIG_MP_MAX_NUM_CPUS; c++) {
		(void)cpu_load_metric_get(c);
	}

	/* ── Emit synthetic 0% load at trace start ───────────────────────────
	 * Emit a perf_cpu_load event with 0% load immediately after priming
	 * the delta counter.  This anchors the CPU Load chart at the very
	 * beginning of the trace (t ≈ 0 s) so the graph spans the full
	 * capture duration without any gap at the left edge.
	 *
	 * Without this, the first real perf_cpu_load event is emitted only
	 * after the first k_sleep(interval_ms) completes (≥ 1 s), leaving a
	 * blank region at the start of the chart.  The synthetic 0% event is
	 * a real CTF event in the trace file — not a visualizer rendering
	 * trick — so it does not cause bounding-rect misalignment.
	 *
	 * Note: cpu_load_metric_get() was already called above to prime the
	 * delta counter, so calling emit() here is safe.  The 0% value is
	 * intentional: no measurement has been taken yet.
	 */
	for (int c = 0; c < CONFIG_MP_MAX_NUM_CPUS; c++) {
		emit("perf_cpu_load", (uint32_t)c, 0U);
	}

	while (module_running) {
		k_sleep(K_MSEC(CONFIG_ZTRACER_PROBE_MOD_INTERVAL_MS));

		/* ── Wall-clock elapsed time for accurate per-thread utilization ─
		 *
		 * ROOT CAUSE FIX:
		 *   k_thread_runtime_stats_all_get().total_cycles is NOT wall-clock
		 *   time. It sums non-idle thread execution cycles only (~470K/s
		 *   when system is idle). Using it as the denominator causes:
		 *     util = exec_delta / total_delta = 127M / 470K = 27,000% → 100%
		 *   for ALL threads including idle threads, even at 0% CPU load.
		 *
		 *   k_cycle_get_64() reads CNTPCT_EL0 (ARM system counter, fixed
		 *   ~62.5 MHz on QEMU Cortex-A53) — true wall-clock elapsed time.
		 *   Using delta_wall as denominator gives correct utilization:
		 *     zt_monitor util = 470K / 62.5M = 0.75%  (correct)
		 *     main util       = ~0   / 62.5M = 0%     (correct)
		 *     idle util       = 63M  / 62.5M = ~100%  (correct: CPU is idle)
		 */
		uint64_t wall_now   = k_cycle_get_64();
		uint64_t delta_wall = (zt_wall_prev > 0U) ? (wall_now - zt_wall_prev) : 0U;
		zt_wall_prev = wall_now;

		/* ── Hardware config events (emitted every interval) ─────────── */
		/* These are static values that never change at runtime.
		 * Emitting every interval ensures the dashboard always captures
		 * them regardless of when trace collection starts. */
		//if (!startup_done) {
        //startup_done = true;
			#ifdef CONFIG_MMU
					emit("perf_mmu_status", 1U, (uint32_t)CONFIG_MMU_PAGE_SIZE);
			#else
					emit("perf_mmu_status", 0U, 0U);
			#endif
		//}

#ifdef CONFIG_HW_STACK_PROTECTION
		emit("perf_guard_band",
		     (uint32_t)CONFIG_MMU_PAGE_SIZE,
		     (uint32_t)ZT_MAX_THREADS);
#else
		emit("perf_guard_band", 0U, 0U);
#endif

		/* ── Thread discovery (snapshot, then process) ───────────────
		 * k_thread_foreach_unlocked() releases the thread-monitor
		 * spinlock while calling the callback, so trace events can be
		 * emitted safely.  We only copy thread ids in the callback;
		 * all table updates and event emissions happen after the
		 * iteration completes.
		 */
		zt_snapshot_count = 0U;
		k_thread_foreach_unlocked(zt_snapshot_cb, NULL);

		zt_retire_exited_threads();

		/* Register any new threads found in the snapshot */
		for (uint32_t j = 0U; j < zt_snapshot_count; j++) {
			(void)zt_get_idx(zt_snapshot[j]);
		}

		/* ── 1. Per-CPU load ──────────────────────────────────────────── */
		for (int c = 0; c < CONFIG_MP_MAX_NUM_CPUS; c++) {
			int load = cpu_load_metric_get(c);
			if (load >= 0) {
				emit("perf_cpu_load", (uint32_t)c, (uint32_t)load);
			}
		}

		/* ── 2. Per-CPU cycles (KCycles = cycles / ZT_CYCLES_SCALE) ─────── */
		for (int c = 0; c < CONFIG_MP_MAX_NUM_CPUS; c++) {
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
				/* perf_sys_util: fraction of total available CPU cycles
				 * spent in non-idle threads.
				 *   numerator   = delta_total (sum of non-idle exec cycles)
				 *   denominator = delta_wall * num_cpus (total available cycles)
				 * Example: 470K / (62.5M * 2) * 100 = 0.38%  (correct at idle)
				 */
				uint32_t util = (uint32_t)
					((delta_total * 100ULL) /
					 (delta_wall * (uint64_t)CONFIG_MP_MAX_NUM_CPUS));
				emit("perf_sys_util", MIN(util, 100U), 0U);
			}

			zt_sys_exec_prev  = sys.execution_cycles;
			zt_sys_total_prev = sys.total_cycles;
			zt_init           = true;
		}

		/* ── 4. Per-thread stats ──────────────────────────────────────── */
		for (uint32_t i = 0U; i < ZT_MAX_THREADS; i++) {
			k_tid_t tid = zt_tbl[i].tid;
			if (tid == NULL) {
				continue;
			}

			/* Continuously broadcast mapping so Python always catches it */
			emit("perf_tid_map", i, (uint32_t)(uintptr_t)tid);
			zt_emit_thread_name(i, tid);

			/* Also re-emit priority, since late trace captures miss the discovery event */
			int prio = k_thread_priority_get(tid);
			emit("perf_thread_prio", i, (uint32_t)(int32_t)prio);

			/* base.cpu only exists when SMP is enabled; on
			 * single-core builds, always use CPU 0. */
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
					/* Use wall-clock delta as denominator (not delta_total).
					 * delta_total = non-idle cycles only (~470K/s at idle),
					 * causing 13,000%+ util. delta_wall = true elapsed time
					 * (~62.5M/s), giving correct per-thread CPU utilization. */
					uint32_t util = (uint32_t)
						((de * 100ULL) / delta_wall);
					emit("perf_thread_util",
					     i, MIN(util, 100U));
				}

				zt_tbl[i].exec_prev = ts.execution_cycles;
			}

			/* k_thread_stack_space_get() requires both
			 * CONFIG_INIT_STACKS and CONFIG_THREAD_STACK_INFO. */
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

				/* Stack allocation and high-watermark.
					 *
					 * perf_stack_alloc:
					 *   arg0 = thread index, arg1 = allocated stack size bytes
					 *
					 * perf_thread_stack:
					 *   arg0 = thread index, arg1 = stack high-watermark bytes
					 *
					 * k_thread_stack_space_get() reports unused stack space based on
					 * the stack fill pattern, so (size - unused) is a high-watermark,
					 * not an instantaneous stack pointer sample.
					 */
					emit("perf_stack_alloc", i, sz);
					emit("perf_thread_stack", i, used);
				}
			}
#endif

#if defined(CONFIG_FRAME_POINTER)
			/* ── Periodic thread call stack sampling ─────────────────
			 * Skip the probe's own monitor thread (zt_tid).
			 * Samples callee_saved.lr and saved FP chain.
			 */
			if (tid != zt_tid) {
				_zt_emit_thread_callstack(i, tid);
			}
#endif
		}

		/* Let the async tracing drain thread catch up before the
		 * heap/slab burst below, avoiding ring-buffer overflow. */
		k_yield();

		/* ── 4b. Shadow table overflow diagnostic ────────────────────── */
#if defined(CONFIG_FRAME_POINTER)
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

				/* perf_heap_pool: arg0 = configured pool size (bytes), arg1 = 0
				 * Emitted every interval so the visualiser always knows the
				 * exact pool size (CONFIG_HEAP_MEM_POOL_SIZE) rather than
				 * estimating it from physical RAM.  Fixes heap-efficiency
				 * calculations in the System Overview panel. */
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

				uint32_t blksz = (uint32_t)slab->info.block_size;

				emit("perf_slab_used", slab_idx, used);
				emit("perf_slab_free", slab_idx, free);
#if defined(CONFIG_MEM_SLAB_TRACE_MAX_UTILIZATION)
				emit("perf_slab_max",  slab_idx,
				     k_mem_slab_max_used_get(slab));
#endif
				/* perf_slab_info: arg0 = slab_idx, arg1 = num_blocks (total capacity)
				 * Emits the exact block count per slab so the visualiser can
				 * show per-slab capacity. */
				emit("perf_slab_info", slab_idx, total);

				/* perf_slab_blksz: arg0 = slab_idx, arg1 = block_size
				 * (bytes). Lets the visualiser compute correct byte
				 * totals per slab instead of assuming a fixed size. */
				emit("perf_slab_blksz", slab_idx, blksz);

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

			/* _end = linker symbol at end of noinit section = true end of
			 * ALL static RAM (.text+.rodata+.data+.bss+noinit).
			 * Old code used __bss_end which missed noinit (~86KB of stacks).
			 * _end - __text_region_start = ELF LOAD MemSiz = 757,760 bytes.
			 * See RAM_TEARDOWN.md for full byte-level verification. */
#ifdef CONFIG_XIP
			/* XIP: .text/.rodata in Flash. RAM = .data + .bss + noinit. */
			static_ram_used = (uint32_t)((uintptr_t)_end - (uintptr_t)_image_ram_start);
#else
			/* Non-XIP: everything in RAM. Total = .text+.rodata+.data+.bss+noinit. */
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
			/* binary_size = .text + .rodata sections size.
			 * Both symbols are in the same region (Flash for XIP, RAM for non-XIP). */
			uint32_t binary_size = (uint32_t)(__rodata_region_end - __text_region_start);

#ifdef CONFIG_XIP
			/* ── XIP build ──────────────────────────────────────────────
			 * Code executes directly from Flash.
			 * binary_size = actual Flash bytes consumed by the image.
			 * perf_rom_used : (flash_used, flash_free)
			 */
			uint32_t flash_used = binary_size;
			uint32_t flash_free = (total_rom > flash_used)
					      ? (total_rom - flash_used) : 0U;
			emit("perf_rom_used",        flash_used,  flash_free);
#else
			/* ── Non-XIP build ──────────────────────────────────────────
			 * Code is loaded into RAM; physical Flash is empty at runtime.
			 * Two separate events for clarity:
			 *   perf_rom_phys  : physical Flash usage (always 0 for non-XIP)
			 *                    arg0 = 0 (flash empty), arg1 = total_rom
			 *   perf_rom_image : compiled binary image size in RAM
			 *                    arg0 = binary_size (.text+.rodata)
			 *                    arg1 = total_rom (flash capacity reference)
			 */
			emit("perf_rom_phys",  0U,          total_rom);
			emit("perf_rom_image", binary_size, total_rom);
#endif
		}
#endif

		/* ── 8. Virtual/Physical Address Space info ──────────────── */
		/* Compile-time constants emitted every interval so the
		 * dashboard always captures them regardless of trace start time.
		 * perf_vas_pas: arg0 = VAS size (bytes), arg1 = PAS size (bytes)
		 * VAS = CONFIG_KERNEL_VM_SIZE (default 8MB)
		 * PAS = CONFIG_SRAM_SIZE * 1024 (physical RAM from DTS)
		 *
		 * CONFIG_KERNEL_VM_SIZE is only defined when
		 * CONFIG_KERNEL_VM_SUPPORT=y.  Fall back to the physical
		 * SRAM size on non-MMU targets. */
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
		 * CONFIG_DEMAND_PAGING_STATS=y.  Guard on _STATS specifically,
		 * not just CONFIG_DEMAND_PAGING. */
#if defined(CONFIG_DEMAND_PAGING_STATS)
		{
			struct k_mem_paging_stats_t pg_stats;

			k_mem_paging_stats_get(&pg_stats);

			/* perf_page_faults: arg0 = total fault count, arg1 = 0 */
			emit("perf_page_faults",
			     (uint32_t)(pg_stats.pagefaults.cnt & 0xFFFFFFFFU),
			     0U);

			/* perf_page_evict: arg0 = dirty evictions, arg1 = clean */
			emit("perf_page_evict",
			     (uint32_t)(pg_stats.eviction.dirty & 0xFFFFFFFFU),
			     (uint32_t)(pg_stats.eviction.clean & 0xFFFFFFFFU));

			/* perf_page_frames: arg0 = total frames, arg1 = page_size
			 * total_frames = PAS / page_size (compile-time constant)
			 * Note: k_mem_num_free_page_frames_get() does not exist in
			 * Zephyr's public API. Use total frames as a reference value.
			 * Free frames can be inferred from eviction stats at runtime. */
			uint32_t total_frames =
				((uint32_t)CONFIG_SRAM_SIZE * 1024U) /
				(uint32_t)CONFIG_MMU_PAGE_SIZE;
			emit("perf_page_frames", total_frames,
			     (uint32_t)CONFIG_MMU_PAGE_SIZE);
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
	memset(zt_tbl, 0, sizeof(zt_tbl));
	return 0;
}

int ztracer_probe_mod_start(void)
{
	if (module_running) {
		return -EALREADY;
	}

	module_running = true;

	/* Do NOT run thread discovery here.
	 *
	 * zt_get_idx() (called from the snapshot loop) emits perf_tid_map/
	 * perf_tname* events.  Calling it from ztracer_probe_mod_start(), which
	 * itself runs from SYS_INIT, means named events are pushed before the
	 * system is fully stable.  Discovery happens in zt_monitor_fn() after
	 * warmup and then every interval, which is safer and sufficient.
	 */
	zt_tid = k_thread_create(
		&zt_tcb,
		zt_stack,
		K_THREAD_STACK_SIZEOF(zt_stack),
		zt_monitor_fn,
		NULL, NULL, NULL,
		CONFIG_ZTRACER_PROBE_MOD_MONITOR_PRIO,
		0,
		K_NO_WAIT);
	k_thread_name_set(zt_tid, "zt_monitor");

	/* ── Investigation 1 Fix call site (OBSOLETE — DO NOT enable) ───────────
	 * If re-enabling the priority boost, uncomment the block below.
	 * See the _zt_boost_tracing_thread_cb definition above for full context.
	 * CONFIRMED OBSOLETE: the root cause is host-side (Investigation 2 fix
	 * in line_tokenizer.py), not firmware-side buffer overflow.
	 */
#if 0
#ifdef CONFIG_TRACING_ASYNC
	/* Boost the async tracing drain thread so it empties the ring buffer
	 * before high-frequency app threads (prio 5) can overflow it.
	 * Must be called AFTER k_thread_name_set() so the name is set before
	 * the foreach callback reads it.
	 */
	k_thread_foreach(_zt_boost_tracing_thread_cb, NULL);
#endif /* CONFIG_TRACING_ASYNC */
#endif /* 0 — Investigation 1 fix, OBSOLETE */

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

/* RESERVED FOR FUTURE USE — NOT CURRENTLY IMPLEMENTED.
 * No threshold is stored and the callback is never invoked.
 * See the @warning in ztracer_probe_mod.h.
 */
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
 * Events emitted:
 *
 *   perf_heap_tid_alloc  (named_event):
 *     arg0 = tid_lo32   — k_current_get() at allocation time
 *     arg1 = size       — requested bytes
 *
 *   perf_heap_tid_free   (named_event):
 *     arg0 = tid_lo32   — k_current_get() at free time
 *     arg1 = size       — bytes freed (looked up from shadow table)
 *
 *   perf_heap_free_ev    (named_event) — NEW: exact ownership pairing:
 *     arg0 = (seq & 0x00FFFFFF) | (flags << 24)
 *            seq   = alloc sequence number of the block being freed
 *            flags = ZT_FREE_FLAG_KFREE (0) or ZT_FREE_FLAG_REALLOC (1)
 *     arg1 = PC of the direct caller of k_free / k_realloc (free-site)
 *     Cost: 1 event per free, no FP walk, 1 register read.
 *
 *   perf_heap_shadow_o (named_event) — shadow table overflow diagnostic:
 *     arg0 = cumulative overflow count since last emission
 *     arg1 = ZT_HEAP_SHADOW_SIZE
 *     Emitted only when the count changes (zero cost in normal operation).
 *
 * Shadow table:
 *   Maps ptr_lo32 → {size, seq} so that the free event can carry both the
 *   allocation size and the sequence number for exact ownership pairing.
 *   Size: ZT_HEAP_SHADOW_SIZE entries × 12 bytes = 1536 bytes overhead.
 *   On overflow: size=0 and seq=ZT_SEQ_NONE are returned; a diagnostic event
 *   is emitted once per overflow run so the host can flag ledger integrity.
 *
 * Guards:
 *   module_running      — skip events before probe starts (UART not ready)
 *   k_current_get() != zt_tid — skip probe thread's own allocations
 *
 * k_calloc coverage:
 *   k_calloc calls k_malloc internally → __wrap_k_malloc fires automatically.
 *   No separate wrap needed; no double-counting.
 *
 * k_realloc coverage:
 *   realloc(NULL, size) → calls k_malloc internally → __wrap_k_malloc fires.
 *   realloc(ptr, 0)     → calls k_free  internally → __wrap_k_free  fires.
 *   realloc(ptr, size)  → calls sys_heap_realloc directly (bypasses k_malloc).
 *                         __wrap_k_realloc handles this case explicitly:
 *                         emits free of old ptr + alloc of new ptr.
 * ═══════════════════════════════════════════════════════════════════════════
 */
#if defined(CONFIG_FRAME_POINTER)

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

/* Emit ARM64 call stack frames for the current allocation.
 *
 * Frame 0: __builtin_return_address(0) — direct caller of k_malloc.
 *          Always safe, no frame pointer required.
 * Frames 1..N: walk the ARM64 FP chain (x29 register).
 *          Requires CONFIG_FRAME_POINTER=y (auto-selected by Kconfig).
 *
 * Event format: perf_heap_cs(arg0, arg1)
 *   arg0 = (seq & 0x00FFFFFF) | (depth << 24)
 *   arg1 = PC address (lower 32 bits of LR)
 *
 * The host groups events by seq to reconstruct the full call chain,
 * then resolves PC → function name via addr2line + zephyr.elf.
 */
/* __noinline ensures _zt_emit_callstack has its own stack frame so that
 * __builtin_frame_address(0) reliably gives _zt_emit_callstack's FP.
 *
 * Root cause of Frame 0 PC=0:
 *   __builtin_return_address(0) returns 0 on this target (unknown compiler
 *   behaviour). Replaced with FP chain walk for ALL frames including Frame 0.
 *
 * FP walk strategy (with __noinline):
 *   __builtin_frame_address(0) = _zt_emit_callstack's FP
 *   fp[0]    = __wrap_k_malloc's FP
 *   fp[0][1] = LR of __wrap_k_malloc = return addr into allocation site = Frame 0
 *   fp[0][0] = allocation site's FP
 *   fp[0][0][1] = LR of allocation site = return addr into caller = Frame 1
 *   ...
 *
 * Skips the walk in ISR context: the ISR stack is not the current
 * thread's stack, so FP-chain-based bounds checks would likely reject
 * every frame anyway, but the explicit check avoids the overhead and
 * any risk of reading unmapped memory.
 */
static __noinline void _zt_emit_callstack(uint32_t seq)
{
	if (k_is_in_isr()) {
		return;
	}

	uint64_t *fp = (uint64_t *)__builtin_frame_address(0);

	if (fp != NULL) { fp = (uint64_t *)fp[0]; }

	for (uint32_t d = 0U; d < ZT_CALLSTACK_DEPTH && fp != NULL; d++) {
		uintptr_t fp_addr = (uintptr_t)fp;
		if (fp_addr < 0x40000000U || fp_addr > 0x60000000U) {
			break;
		}
		uint64_t lr = fp[1];
		if (lr == 0U || (lr & 3U) != 0U) {
			break;
		}
		sys_trace_named_event("perf_heap_cs",
			(seq & 0x00FFFFFFU) | (d << 24),
			(uint32_t)lr);
		fp = (uint64_t *)fp[0];
	}
}

/* Returns true when it is safe and meaningful to emit heap tracking events.
 * Conditions:
 *   1. module_running: probe has started, UART backend is initialized.
 *   2. zt_tid check: skip the probe's own monitor thread to avoid
 *      self-tracking noise (zt_tid is NULL before the thread is created,
 *      so the NULL check prevents a false match during early startup).
 */
static inline bool _zt_heap_track_active(void)
{
	return module_running && (zt_tid == NULL || k_current_get() != zt_tid);
}

/* ── Shadow table: ptr_lo32 → size ──────────────────────────────────────────
 * Stores the allocation size so that the free event can carry it.
 * Allows the host to compute CURRENT outstanding bytes per thread.
 * 64 slots × 8 bytes = 512 bytes RAM overhead.
 * ISR-safe via k_spinlock.
 */
/* Sentinel: seq value returned when a free has no matching shadow entry.
 * 0x00FFFFFF is the maximum 24-bit seq value and is used as a sentinel
 * because the probe wraps the counter at 0x00FFFFFF anyway.
 */
#define ZT_SEQ_NONE          0x00FFFFFFU

/* Free-site flags packed into the upper 8 bits of perf_heap_free_ev.arg0. */
#define ZT_FREE_FLAG_KFREE   0U   /* plain k_free() call                  */
#define ZT_FREE_FLAG_REALLOC 1U   /* k_realloc() old-block release        */

/* Shadow table: 128 slots × 12 bytes = 1536 bytes.
 * Doubled from 64 to reduce overflow probability for workloads with many
 * simultaneously outstanding allocations.
 */
#define ZT_HEAP_SHADOW_SIZE  128U

static struct {
	uint32_t ptr;   /* user pointer lo32 (0 = free slot)  */
	uint32_t size;  /* requested size in bytes             */
	uint32_t seq;   /* alloc sequence number (24-bit)      */
} _zt_heap_shadow[ZT_HEAP_SHADOW_SIZE];

static struct k_spinlock _zt_heap_lock;

/* Overflow counter — incremented under _zt_heap_lock (no atomic needed).
 * Emitted as perf_heap_shadow_o when it changes, so the host can flag
 * ledger integrity issues without spamming the trace on every overflow.
 */
static uint32_t _zt_shadow_overflow;
static uint32_t _zt_shadow_overflow_last_emitted;

/* Store ptr → {size, seq} in the shadow table.
 * On overflow the entry is silently dropped; _zt_shadow_overflow is
 * incremented so the periodic sampler can emit a diagnostic event.
 */
static void _zt_shadow_store(uint32_t ptr_lo32, uint32_t sz, uint32_t seq)
{
	k_spinlock_key_t key = k_spin_lock(&_zt_heap_lock);
	bool stored = false;

	for (uint32_t i = 0U; i < ZT_HEAP_SHADOW_SIZE; i++) {
		if (_zt_heap_shadow[i].ptr == 0U) {
			_zt_heap_shadow[i].ptr  = ptr_lo32;
			_zt_heap_shadow[i].size = sz;
			_zt_heap_shadow[i].seq  = seq;
			stored = true;
			break;
		}
	}
	if (!stored) {
		_zt_shadow_overflow++;
	}
	k_spin_unlock(&_zt_heap_lock, key);
}

/* Pop ptr from the shadow table.
 * Returns the allocation size; writes the alloc seq to *out_seq.
 * If not found, returns 0 and writes ZT_SEQ_NONE to *out_seq.
 */
static uint32_t _zt_shadow_pop(uint32_t ptr_lo32, uint32_t *out_seq)
{
	uint32_t sz  = 0U;
	uint32_t seq = ZT_SEQ_NONE;
	k_spinlock_key_t key = k_spin_lock(&_zt_heap_lock);

	for (uint32_t i = 0U; i < ZT_HEAP_SHADOW_SIZE; i++) {
		if (_zt_heap_shadow[i].ptr == ptr_lo32) {
			sz  = _zt_heap_shadow[i].size;
			seq = _zt_heap_shadow[i].seq;
			_zt_heap_shadow[i].ptr  = 0U;
			_zt_heap_shadow[i].size = 0U;
			_zt_heap_shadow[i].seq  = 0U;
			break;
		}
	}
	k_spin_unlock(&_zt_heap_lock, key);
	if (out_seq != NULL) {
		*out_seq = seq;
	}
	return sz;
}

void *__wrap_k_malloc(size_t size)
{
	void *ptr = __real_k_malloc(size);

	if (ptr != NULL && _zt_heap_track_active()) {
		uint32_t ptr_lo32 = (uint32_t)(uintptr_t)ptr;

		/* Generate seq BEFORE _zt_shadow_store so the shadow entry
		 * carries the seq for exact ownership pairing on free.
		 */
		uint32_t seq = (uint32_t)atomic_inc(&_zt_alloc_seq) & 0x00FFFFFFU;
		_zt_shadow_store(ptr_lo32, (uint32_t)size, seq);

		sys_trace_named_event("perf_heap_tid_alloc",
			(uint32_t)(uintptr_t)k_current_get(),
			(uint32_t)size);

		/* Link seq to ptr, bind size to seq, bind tid to seq (all order-independent).
		 * perf_heap_alloc_tid eliminates the SMP positional-zip race on the host:
		 * the host can now look up tid directly from seq without relying on a
		 * timestamp-window zip of two independent event streams.
		 */
		sys_trace_named_event("perf_heap_alloc_seq", seq, ptr_lo32);
		sys_trace_named_event("perf_heap_alloc_sz",  seq, (uint32_t)size);
		sys_trace_named_event("perf_heap_alloc_tid", seq,
			(uint32_t)(uintptr_t)k_current_get());
		_zt_emit_callstack(seq);
	}
	return ptr;
}

void __wrap_k_free(void *ptr)
{
	if (ptr != NULL && _zt_heap_track_active()) {
		uint32_t seq = ZT_SEQ_NONE;
		uint32_t sz  = _zt_shadow_pop((uint32_t)(uintptr_t)ptr, &seq);

		sys_trace_named_event("perf_heap_tid_free",
			(uint32_t)(uintptr_t)k_current_get(),
			sz);

		/* perf_heap_free_ev: exact ownership pairing for the Call-Chain
		 * Memory Ledger (Tab 3 of the Heap Profiler).
		 *
		 * arg0 = (seq & 0x00FFFFFF) | (ZT_FREE_FLAG_KFREE << 24)
		 *   seq = alloc sequence number of the block being freed.
		 *         ZT_SEQ_NONE when the block was not in the shadow table
		 *         (allocated before the probe started, or table overflow).
		 * arg1 = PC of the direct caller of k_free (free-site attribution).
		 *   __builtin_return_address(0) is a single register read with
		 *   CONFIG_FRAME_POINTER=y — no FP walk, no loop, zero overhead.
		 */
		sys_trace_named_event("perf_heap_free_ev",
			(seq & 0x00FFFFFFU) | (ZT_FREE_FLAG_KFREE << 24),
			(uint32_t)(uintptr_t)__builtin_return_address(0));
	}
	__real_k_free(ptr);
}

void *__wrap_k_realloc(void *ptr, size_t size)
{
	void *new_ptr = __real_k_realloc(ptr, size);

	/* Only handle the non-trivial case: ptr != NULL && size != 0.
	 *
	 * k_realloc(NULL, size) calls k_malloc internally → __wrap_k_malloc fires.
	 * k_realloc(ptr, 0)    calls k_free  internally → __wrap_k_free  fires.
	 * Emitting here for those cases would double-count — skip them.
	 *
	 * For ptr != NULL && size != 0, k_realloc calls sys_heap_realloc directly,
	 * bypassing k_malloc/k_free entirely. We must handle it here.
	 */
	if (ptr != NULL && size != 0U && _zt_heap_track_active()) {
		/* Old block freed — look up its size+seq and emit free events. */
		uint32_t old_seq = ZT_SEQ_NONE;
		uint32_t old_sz  = _zt_shadow_pop((uint32_t)(uintptr_t)ptr, &old_seq);

		sys_trace_named_event("perf_heap_tid_free",
			(uint32_t)(uintptr_t)k_current_get(),
			old_sz);

		/* perf_heap_free_ev for the realloc-induced release. */
		sys_trace_named_event("perf_heap_free_ev",
			(old_seq & 0x00FFFFFFU) | (ZT_FREE_FLAG_REALLOC << 24),
			(uint32_t)(uintptr_t)__builtin_return_address(0));

		/* New block allocated — generate seq first, then store. */
		if (new_ptr != NULL) {
			uint32_t new_seq = (uint32_t)atomic_inc(&_zt_alloc_seq)
					   & 0x00FFFFFFU;
			_zt_shadow_store((uint32_t)(uintptr_t)new_ptr,
					 (uint32_t)size, new_seq);
			sys_trace_named_event("perf_heap_tid_alloc",
				(uint32_t)(uintptr_t)k_current_get(),
				(uint32_t)size);
			sys_trace_named_event("perf_heap_alloc_seq",
				new_seq, (uint32_t)(uintptr_t)new_ptr);
			sys_trace_named_event("perf_heap_alloc_sz",
				new_seq, (uint32_t)size);
			sys_trace_named_event("perf_heap_alloc_tid",
				new_seq, (uint32_t)(uintptr_t)k_current_get());
			/* Emit the call stack for the new block, mirroring
			 * __wrap_k_malloc, so the Heap Profiler's Allocation
			 * Table, Flamegraph, and Call-Chain Ledger (which all
			 * require perf_heap_cs frames) can see it. */
			_zt_emit_callstack(new_seq);
		}
	}
	return new_ptr;
}

#endif /* CONFIG_FRAME_POINTER */

/* ═══════════════════════════════════════════════════════════════════════════
 * Periodic thread call stack sampling
 *
 * Samples the call stack of every active thread at each probe interval.
 * Uses thread->callee_saved.x29 (saved FP at context switch) to walk the
 * ARM64 frame chain.
 *
 * Event format: perf_cs_thread(arg0, arg1)
 *   arg0 = (thread_idx & 0xFFFF) | (depth << 16)
 *   arg1 = PC address (lower 32 bits of LR)
 *
 * The host groups events by thread_idx to build per-thread call profiles,
 * then resolves PC to function names via addr2line + zephyr.elf.
 * ═══════════════════════════════════════════════════════════════════════════
 */
#if defined(CONFIG_FRAME_POINTER)

static void _zt_emit_thread_callstack(uint32_t thread_idx, k_tid_t tid)
{
	struct k_thread *t = (struct k_thread *)tid;

	/* Frame 0: LR saved at context switch = where thread was preempted. */
	uint32_t lr0 = (uint32_t)(uintptr_t)t->callee_saved.lr;
	if (lr0 != 0U && (lr0 & 3U) == 0U) {
		sys_trace_named_event("perf_cs_thread",
			(thread_idx & 0xFFFFU) | (0U << 16),
			lr0);
	}

	/* Frames 1..N: walk ARM64 FP chain from saved x29. */
	uint64_t *fp = (uint64_t *)(uintptr_t)t->callee_saved.x29;

	for (uint32_t d = 1U; d < ZT_CALLSTACK_DEPTH && fp != NULL; d++) {
		uintptr_t fp_addr = (uintptr_t)fp;
		if (fp_addr < 0x40000000U || fp_addr > 0x60000000U) {
			break;
		}
		uint64_t lr = fp[1];
		if (lr == 0U || (lr & 3U) != 0U) {
			break;
		}
		sys_trace_named_event("perf_cs_thread",
			(thread_idx & 0xFFFFU) | (d << 16),
			(uint32_t)lr);
		fp = (uint64_t *)fp[0];
	}
}

/* Emit perf_heap_shadow_o if the overflow counter has changed since the
 * last emission.  Called once per monitor interval from zt_monitor_fn.
 * Zero cost when no overflow has occurred.
 */
static void _zt_emit_shadow_ovf_if_needed(void)
{
	/* Read under lock to get a consistent snapshot. */
	k_spinlock_key_t key = k_spin_lock(&_zt_heap_lock);
	uint32_t current = _zt_shadow_overflow;
	k_spin_unlock(&_zt_heap_lock, key);

	if (current != _zt_shadow_overflow_last_emitted) {
		sys_trace_named_event("perf_heap_shadow_o",
			current, ZT_HEAP_SHADOW_SIZE);
		_zt_shadow_overflow_last_emitted = current;
	}
}

#endif /* CONFIG_FRAME_POINTER */

/* ═══════════════════════════════════════════════════════════════════════════
 * SYS_INIT auto-start — zero dependency on main application
 *
 * Registers the probe to start automatically during the APPLICATION init level.
 * This guarantees the probe will monitor any application just by being linked.
 * ═══════════════════════════════════════════════════════════════════════════
 */
#if defined(CONFIG_ZTRACER_PROBE_MOD_ENABLED)

static int _ztp_sys_init(void)
{
	ztracer_probe_mod_init();
	return ztracer_probe_mod_start();
}

SYS_INIT(_ztp_sys_init, APPLICATION, CONFIG_APPLICATION_INIT_PRIORITY);

#endif /* CONFIG_ZTRACER_PROBE_MOD_ENABLED */
