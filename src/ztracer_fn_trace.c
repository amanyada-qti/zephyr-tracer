// Copyright (c) 2024 Qualcomm Innovation Center, Inc. All rights reserved.
// SPDX-License-Identifier: BSD-3-Clause-Clear

/**
 * @file ztracer_fn_trace.c
 * @brief GCC -finstrument-functions entry/exit hooks for function tracing.
 *
 * Emits perf_fn_enter/perf_fn_exit CTF events for every instrumented
 * function. Only targets compiled with -finstrument-functions trigger
 * these hooks (see CONFIG_ZTRACER_FN_TRACE_APP and src/CMakeLists.txt).
 */

#include <zephyr/kernel.h>
#include <zephyr/tracing/tracing.h>

/**
 * @brief Entry hook called by GCC at the start of every instrumented
 *        function.
 *
 * @param this_fn   Address of the function being entered.
 * @param call_site Unused; the current thread id is emitted instead.
 */
void __attribute__((no_instrument_function))
__cyg_profile_func_enter(void *this_fn, void *call_site)
{
	ARG_UNUSED(call_site);

	if (k_is_pre_kernel()) {
		return;
	}

	sys_trace_named_event("perf_fn_enter",
		(uint32_t)(uintptr_t)this_fn,
		(uint32_t)(uintptr_t)k_current_get());
}

/**
 * @brief Exit hook called by GCC at every return point of every
 *        instrumented function.
 *
 * @param this_fn   Address of the function being exited.
 * @param call_site Unused; the current thread id is emitted instead.
 */
void __attribute__((no_instrument_function))
__cyg_profile_func_exit(void *this_fn, void *call_site)
{
	ARG_UNUSED(call_site);

	if (k_is_pre_kernel()) {
		return;
	}

	sys_trace_named_event("perf_fn_exit",
		(uint32_t)(uintptr_t)this_fn,
		(uint32_t)(uintptr_t)k_current_get());
}
