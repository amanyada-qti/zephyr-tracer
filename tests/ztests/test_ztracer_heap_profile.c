// Copyright (c) 2024 Qualcomm Innovation Center, Inc. All rights reserved.
// SPDX-License-Identifier: BSD-3-Clause-Clear

/**
 * @file test_ztracer_heap_profile.c
 * @brief Ztest suite exercising k_malloc/k_realloc/k_free under the
 *        zTracer heap profiler's link-time --wrap interception.
 *
 * Only observes externally visible malloc/realloc/free behaviour, which
 * is unchanged whether or not CONFIG_ZTRACER_HEAP_PROFILE is enabled, so
 * these tests validate ordinary heap correctness on every target while
 * also smoke-testing the wrapped path when it is active.
 */

#include <string.h>
#include <zephyr/kernel.h>
#include <zephyr/ztest.h>

ZTEST(ztracer_heap_suite, test_malloc_free_roundtrip)
{
	void *p = k_malloc(64);

	zassert_not_null(p, "k_malloc(64) must succeed");

	memset(p, 0xAB, 64);

	k_free(p);
}

ZTEST(ztracer_heap_suite, test_malloc_zero_or_free_null_are_safe)
{
	/* Freeing NULL must be a safe no-op (mirrors the wrapped
	 * __wrap_k_free()'s ptr != NULL guard). */
	k_free(NULL);

	/* A zero-size allocation is implementation-defined but must not
	 * crash whichever way it resolves. */
	void *p = k_malloc(0);

	if (p != NULL) {
		k_free(p);
	}
}

ZTEST(ztracer_heap_suite, test_realloc_grows_and_preserves_data)
{
	uint8_t *p = (uint8_t *)k_malloc(32);

	zassert_not_null(p, "initial k_malloc(32) must succeed");

	for (int i = 0; i < 32; i++) {
		p[i] = (uint8_t)i;
	}

	uint8_t *grown = (uint8_t *)k_realloc(p, 128);

	zassert_not_null(grown, "k_realloc() growing 32 -> 128 bytes must succeed");

	for (int i = 0; i < 32; i++) {
		zassert_equal(grown[i], (uint8_t)i,
			      "k_realloc() must preserve original bytes (index %d)", i);
	}

	k_free(grown);
}

ZTEST(ztracer_heap_suite, test_multiple_allocations_do_not_alias)
{
	void *a = k_malloc(16);
	void *b = k_malloc(16);

	zassert_not_null(a, "first k_malloc(16) must succeed");
	zassert_not_null(b, "second k_malloc(16) must succeed");
	zassert_not_equal(a, b,
			   "two live allocations must not return the same pointer");

	memset(a, 0x11, 16);
	memset(b, 0x22, 16);

	zassert_equal(((uint8_t *)a)[0], 0x11, "write to 'a' must not alias 'b'");
	zassert_equal(((uint8_t *)b)[0], 0x22, "write to 'b' must not alias 'a'");

	k_free(a);
	k_free(b);
}

ZTEST_SUITE(ztracer_heap_suite, NULL, NULL, NULL, NULL, NULL);