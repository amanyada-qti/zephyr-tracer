// Copyright (c) 2024 Qualcomm Innovation Center, Inc. All rights reserved.
// SPDX-License-Identifier: BSD-3-Clause-Clear

/*
 * @file dummy_apps.h
 * @brief Dummy Apps — public API (DEMO ONLY)
 *
 * Call dummy_apps_start() from main() to create all dummy module threads.
 * This follows the EXACT same pattern as zephyr_app_profiler_start():
 *   - Threads created from main() (not SYS_INIT)
 *   - CPU 1 picks up first thread (idle CPU)
 *   - CPU 0 picks up remaining threads after main() calls k_sleep()
 *   - Both CPUs show load naturally — no CPU pinning needed
 */

#ifndef DUMMY_APPS_H
#define DUMMY_APPS_H

#ifdef __cplusplus
extern "C" {
#endif

/**
 * @brief Start all enabled dummy modules.
 *
 * Creates all dummy module threads. Must be called from main() AFTER
 * the kernel is fully initialized (same timing as zephyr_app_profiler_start).
 * The zTracer probe will auto-discover all created threads via k_thread_foreach().
 */
void dummy_apps_start(void);

#ifdef __cplusplus
}
#endif

#endif /* DUMMY_APPS_H */
