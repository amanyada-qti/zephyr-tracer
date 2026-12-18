// Copyright (c) 2024 Qualcomm Innovation Center, Inc. All rights reserved.
// SPDX-License-Identifier: BSD-3-Clause-Clear

/*
 *
 * @file ztracer_probe_mod.h
 * @brief zTracer Probe Module API
 *
 * The probe module provides passive system-wide profiling and monitoring
 * for Zephyr RTOS applications. It observes CPU load, thread execution times,
 * migrations, and system memory statistics, emitting them as CTF named events.
 */

#ifndef ZTRACER_PROBE_MOD_H
#define ZTRACER_PROBE_MOD_H

#include <zephyr/kernel.h>
#include <stdint.h>

#ifdef __cplusplus
extern "C" {
#endif

/**
 * @brief Initialize the zTracer Probe Module.
 * @return 0 on success.
 */
int ztracer_probe_mod_init(void);

/**
 * @brief Start the monitor thread.
 * @return 0 on success, -EALREADY if already running.
 */
int ztracer_probe_mod_start(void);

/**
 * @brief Stop the monitor thread.
 */
void ztracer_probe_mod_stop(void);

/**
 * @brief Callback type invoked once when CPU load crosses a threshold.
 *
 * Called from the monitor thread context.
 * Invoked at most once (one-shot) per registered threshold.
 * The callback must not block for long.
 *
 * @param load_x10  CPU load in 0.1% units at the time of crossing
 *                  (e.g., 823 = 82.3%)
 */
typedef void (*ztracer_probe_mod_threshold_cb_t)(uint32_t load_x10);

/**
 * @brief Register a one-shot callback for when CPU load crosses a threshold.
 *
 * @warning RESERVED FOR FUTURE USE — NOT CURRENTLY IMPLEMENTED.
 *          The current implementation is a no-op stub: it discards both
 *          arguments and always returns 0.  No threshold is stored and the
 *          callback is never invoked.  Do not rely on this API until this
 *          notice is removed.
 *
 * @param threshold_x10  Load threshold in 0.1% units (e.g., 800 = 80.0%)
 * @param cb             Callback to invoke on threshold crossing (NULL to clear)
 * @return 0 on success
 */
int ztracer_probe_mod_set_load_threshold(uint32_t threshold_x10,
					 ztracer_probe_mod_threshold_cb_t cb);

#ifdef __cplusplus
}
#endif

#endif /* ZTRACER_PROBE_MOD_H */
