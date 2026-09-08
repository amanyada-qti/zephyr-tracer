/*
 * SPDX-License-Identifier: Apache-2.0
 *
 * @file main.c
 * @brief Minimal application entry point for zTracer Probe
 *
 * This file is compiled when CONFIG_ZEPHYR_APP_PROFILER_ENABLED=n.
 * The zTracer Probe Module auto-starts itself via SYS_INIT.
 * The dummy real-life scenario modules also auto-start via SYS_INIT.
 */

#include <zephyr/kernel.h>

int main(void)
{
	/* ztracer_probe auto-starts via SYS_INIT in ztracer_probe_mod.c.
	 * Dummy modules auto-start via SYS_INIT in their respective files.
	 * This file does nothing but keep the system alive.
	 */
	while (1) {
		k_sleep(K_SECONDS(60));
	}

	return 0;
}
