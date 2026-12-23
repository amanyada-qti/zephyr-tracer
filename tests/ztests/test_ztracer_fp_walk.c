// Copyright (c) 2024 Qualcomm Innovation Center, Inc. All rights reserved.
// SPDX-License-Identifier: BSD-3-Clause-Clear

/**
 * @file test_ztracer_fp_walk.c
 * @brief Ztest suite for the architecture-portable frame-pointer chain
 *        walking primitives in ztracer_fp_walk.h.
 *
 * The real tests only build when ZT_HAVE_FP_WALK is non-zero (ARM or
 * ARM64). On other architectures a single skipped placeholder test keeps
 * the suite list stable across targets.
 */

#include <zephyr/kernel.h>
#include <zephyr/ztest.h>

#include "ztracer_fp_walk.h"

#if ZT_HAVE_FP_WALK

/* Non-inlined helper so ZT_FP_SELF() inside it reliably captures its own
 * frame, mirroring the real usage pattern in ztracer_probe_mod.c's
 * _zt_emit_callstack(). */
static __noinline zt_fpword_t *get_self_fp(void)
{
	return ZT_FP_SELF();
}

ZTEST(ztracer_fp_walk_suite, test_fp_self_is_valid)
{
	zt_fpword_t *fp = get_self_fp();

	zassert_not_null(fp, "ZT_FP_SELF() must not return NULL on this thread's stack");
	zassert_true(zt_fp_valid(fp),
		     "the current thread's own frame pointer must pass zt_fp_valid()");
}

ZTEST(ztracer_fp_walk_suite, test_fp_valid_rejects_null_and_bad_addr)
{
	zassert_false(zt_fp_valid(NULL), "zt_fp_valid(NULL) must be false");

	/* An address far outside any RAM/VM window (address 0x1) must be
	 * rejected. */
	zassert_false(zt_fp_valid((const zt_fpword_t *)(uintptr_t)0x1),
		      "zt_fp_valid() must reject an obviously invalid address");
}

ZTEST(ztracer_fp_walk_suite, test_fp_in_stack_matches_current_thread)
{
	zt_fpword_t *fp = get_self_fp();
	struct k_thread *self = (struct k_thread *)k_current_get();

	zassert_true(zt_fp_in_stack(fp, self),
		     "the current thread's own frame pointer must lie within its own stack");
}

ZTEST(ztracer_fp_walk_suite, test_fp_increasing_semantics)
{
	zt_fpword_t *fp = get_self_fp();

	/* First frame (last_fp == NULL) always passes. */
	zassert_true(zt_fp_increasing(fp, NULL),
		     "zt_fp_increasing() with last_fp=NULL must always be true");

	/* A strictly higher address than fp must report increasing. */
	zt_fpword_t *higher = (zt_fpword_t *)((uintptr_t)fp + sizeof(zt_fpword_t) * 4U);

	zassert_true(zt_fp_increasing(higher, fp),
		     "a strictly higher fp must be reported as increasing");

	/* A non-increasing (equal or lower) address must be rejected. */
	zassert_false(zt_fp_increasing(fp, fp),
		      "an equal fp must not be reported as increasing");
	zassert_false(zt_fp_increasing(fp, higher),
		      "a lower fp than last_fp must not be reported as increasing");
}

ZTEST(ztracer_fp_walk_suite, test_lr_valid_rejects_zero_and_misaligned)
{
	zassert_false(zt_lr_valid(0U), "zt_lr_valid(0) must be false");

	/* ZT_LR_ALIGN_MASK is 3 on ARM64 (4-byte align) and 1 on ARM32
	 * (2-byte align for Thumb interworking). An address with all
	 * low bits set is therefore always misaligned on either arch. */
	uintptr_t misaligned = (uintptr_t)0x1003U;

	zassert_false(zt_lr_valid(misaligned),
		      "a misaligned, non-zero address must fail zt_lr_valid()");
}

ZTEST(ztracer_fp_walk_suite, test_ra_in_text_rejects_non_text_address)
{
	/* Address 0x4 is below any realistic text region start and must be
	 * rejected without needing to know the exact text bounds. */
	zassert_false(zt_ra_in_text((uintptr_t)0x4U),
		      "an address far below __text_region_start must fail zt_ra_in_text()");
}

ZTEST(ztracer_fp_walk_suite, test_ra_in_text_accepts_a_known_function)
{
	/* The address of this very test function's own entry point must lie
	 * within the kernel's text region. */
	uintptr_t self_fn = (uintptr_t)&test_ra_in_text_accepts_a_known_function;

	zassert_true(zt_ra_in_text(self_fn),
		     "the address of a compiled-in function must lie in the text region");
}

#else /* !ZT_HAVE_FP_WALK */

ZTEST(ztracer_fp_walk_suite, test_fp_walk_not_supported_on_this_arch)
{
	/* Placeholder so the suite always has at least one test case on
	 * architectures without frame-pointer walk support. */
	ztest_test_skip();
}

#endif /* ZT_HAVE_FP_WALK */

ZTEST_SUITE(ztracer_fp_walk_suite, NULL, NULL, NULL, NULL, NULL);