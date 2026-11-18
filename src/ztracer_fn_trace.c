/* SPDX-License-Identifier: BSD-3-Clause */
/*
 * ztracer_fn_trace.c — GCC -finstrument-functions hooks
 *
 * Provides __cyg_profile_func_enter/exit hooks that emit CTF events:
 *   perf_fn_enter / perf_fn_exit:
 *     arg0 = function address (lower 32 bits)
 *     arg1 = raw TID (lower 32 bits of k_current_get())
 *
 * Guards:
 *   - Pre-kernel: returns immediately before the scheduler starts.
 *   - No recursion: __attribute__((no_instrument_function)) prevents
 *     the hooks from being instrumented themselves.
 *
 * Scope: only targets compiled with -finstrument-functions trigger these
 * hooks. Controlled via CONFIG_ZTRACER_FN_TRACE_APP and CMakeLists.txt.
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

	/* Pre-kernel guard: k_current_get() is invalid before the scheduler
	 * starts, and tracing calls before CTF init cause a Data Abort on balsam. */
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