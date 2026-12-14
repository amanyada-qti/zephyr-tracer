/*
 * SPDX-License-Identifier: Apache-2.0
 *
 * @file ztracer_fn_trace.c
 * @brief GCC -finstrument-functions hooks for passive function entry/exit tracing.
 *
 * GCC inserts calls to __cyg_profile_func_enter() and __cyg_profile_func_exit()
 * at the entry and exit of every function compiled with -finstrument-functions.
 * This file provides those two hooks, emitting CTF named events that the
 * zTracer visualizer reconstructs into a per-thread call timeline.
 *
 * ── Event encoding ────────────────────────────────────────────────────────────
 *
 *   perf_fn_enter / perf_fn_exit:
 *     arg0 = function address (lower 32 bits of this_fn)
 *     arg1 = raw TID         (lower 32 bits of k_current_get())
 *
 * The host-side stack machine in call_timeline.py groups events by tid,
 * pushes on enter, pops on matching exit, and reconstructs the nested
 * call tree with exact entry/exit timestamps.
 *
 * ── Reentrancy ────────────────────────────────────────────────────────────────
 *
 * __attribute__((no_instrument_function)) prevents GCC from inserting hooks
 * into these functions themselves, breaking any recursion at the compiler
 * level — no runtime guard needed for Tier 1 (dummy_apps only) because the
 * Zephyr kernel and probe code are never instrumented.
 *
 * ── Scope ─────────────────────────────────────────────────────────────────────
 *
 * Controlled entirely by CMake / Kconfig.  Only source files compiled with
 * -finstrument-functions will trigger these hooks.  The probe itself and the
 * Zephyr kernel are never instrumented.
 *
 *   CONFIG_ZTRACER_FN_TRACE_OFF  (default) — these hooks are always compiled
 *                                             in (this file is unconditional),
 *                                             but no source file is compiled
 *                                             with -finstrument-functions, so
 *                                             GCC never inserts calls to them.
 *   CONFIG_ZTRACER_FN_TRACE_APP  (Tier 1)  — dummy_network.c only (see
 *                                             dummy_apps/CMakeLists.txt)
 *   CONFIG_ZTRACER_FN_TRACE_ALL  (Tier 2)  — all app code, QEMU/PTY only
 */

#include <zephyr/kernel.h>
#include <zephyr/tracing/tracing.h>

/* ── Entry hook ──────────────────────────────────────────────────────────────
 *
 * Called by GCC at the entry of every instrumented function.
 *
 * this_fn   : address of the function being entered
 * call_site : address of the call instruction (not used — arg1 carries tid)
 */
void __attribute__((no_instrument_function))
__cyg_profile_func_enter(void *this_fn, void *call_site)
{
	ARG_UNUSED(call_site);

	/* Pre-kernel guard (adopted from ztracer_probe_wasp): k_current_get()
	 * is invalid before the scheduler starts, and tracing calls before
	 * CTF init can crash on some targets. */
	if (k_is_pre_kernel()) {
		return;
	}

	sys_trace_named_event("perf_fn_enter",
		(uint32_t)(uintptr_t)this_fn,
		(uint32_t)(uintptr_t)k_current_get());
}

/* ── Exit hook ───────────────────────────────────────────────────────────────
 *
 * Called by GCC at every return point of every instrumented function.
 * GCC handles early returns, goto, and nested returns automatically —
 * the exit hook fires on every code path that leaves the function.
 *
 * this_fn   : address of the function being exited
 * call_site : address of the call instruction (not used)
 */
void __attribute__((no_instrument_function))
__cyg_profile_func_exit(void *this_fn, void *call_site)
{
	ARG_UNUSED(call_site);

	/* Pre-kernel guard: same reason as the entry hook. */
	if (k_is_pre_kernel()) {
		return;
	}

	sys_trace_named_event("perf_fn_exit",
		(uint32_t)(uintptr_t)this_fn,
		(uint32_t)(uintptr_t)k_current_get());
}
