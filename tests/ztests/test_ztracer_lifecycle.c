// Copyright (c) 2024 Qualcomm Innovation Center, Inc. All rights reserved.
// SPDX-License-Identifier: BSD-3-Clause-Clear

/**
 * @file test_ztracer_lifecycle.c
 * @brief Ztest suite for the zTracer probe module's init/start/stop
 *        lifecycle and threshold-callback registration API.
 *
 * The probe auto-starts via SYS_INIT before these tests run, so they
 * exercise the public API's idempotency and error paths against that
 * running instance rather than a pristine, never-started module.
 */

#include <errno.h>
#include <zephyr/kernel.h>
#include <zephyr/ztest.h>

#include "ztracer_probe_mod.h"

ZTEST(ztracer_lifecycle_suite, test_start_twice_returns_ealready)
{
	/* The probe auto-starts via SYS_INIT before this test runs, so a
	 * second start attempt must be rejected with -EALREADY. */
	int rc = ztracer_probe_mod_start();

	zassert_equal(rc, -EALREADY,
		      "starting an already-running probe must return -EALREADY, got %d",
		      rc);
}

ZTEST(ztracer_lifecycle_suite, test_stop_then_restart_succeeds)
{
	/* Stop the auto-started monitor thread. */
	ztracer_probe_mod_stop();

	/* Stopping an already-stopped probe must be a safe no-op. */
	ztracer_probe_mod_stop();

	/* Re-initialize state and start again; must succeed cleanly. */
	int rc_init = ztracer_probe_mod_init();

	zassert_equal(rc_init, 0, "ztracer_probe_mod_init() must return 0, got %d",
		      rc_init);

	int rc_start = ztracer_probe_mod_start();

	zassert_equal(rc_start, 0,
		      "ztracer_probe_mod_start() after stop must return 0, got %d",
		      rc_start);

	/* Leave the probe running again so later suites observe the normal
	 * steady state (mirrors boot behaviour). */
}

ZTEST(ztracer_lifecycle_suite, test_set_load_threshold_accepts_and_clears)
{
	/* Registering a callback must succeed. */
	int rc_set = ztracer_probe_mod_set_load_threshold(800U, NULL);

	zassert_equal(rc_set, 0,
		      "ztracer_probe_mod_set_load_threshold() must return 0, got %d",
		      rc_set);

	/* Clearing (NULL callback) must also succeed. */
	int rc_clear = ztracer_probe_mod_set_load_threshold(0U, NULL);

	zassert_equal(rc_clear, 0,
		      "clearing the load threshold callback must return 0, got %d",
		      rc_clear);
}

ZTEST_SUITE(ztracer_lifecycle_suite, NULL, NULL, NULL, NULL, NULL);