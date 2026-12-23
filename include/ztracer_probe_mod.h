// Copyright (c) 2024 Qualcomm Innovation Center, Inc. All rights reserved.
// SPDX-License-Identifier: BSD-3-Clause-Clear

/**
 * @file ztracer_probe_mod.h
 * @brief Public API for the zTracer passive monitoring probe.
 *
 * The probe observes CPU load, thread execution, migrations, and memory
 * usage across the whole system, emitting the results as CTF named events.
 */

#ifndef ZTRACER_PROBE_MOD_H
#define ZTRACER_PROBE_MOD_H

#include <zephyr/kernel.h>
#include <stdint.h>

#ifdef __cplusplus
extern "C" {
#endif

#if defined(CONFIG_TRACING_BACKEND_RAM)

/**
 * @brief True once the RAM tracing buffer has been reset and sentinel-filled
 *        this boot via ztracer_ram_reset_and_sentinel_fill().
 *
 * When true, ztracer_ram_fill_level() scans for the sentinel pattern to
 * find the fill boundary. When false (e.g. CONFIG_ZTRACER_BOOT_TIME_ENABLE=y,
 * where tracing starts before the buffer is ever sentinel-filled), it falls
 * back to scanning for the last non-zero byte.
 */
extern bool ztracer_ram_sentinel_active;

/**
 * @brief Reset the RAM tracing backend and sentinel-fill its buffer.
 *
 * Resets the backend's internal write position to 0 and fills the buffer
 * with a non-zero sentinel byte pattern (instead of zeros), so the next
 * byte written by the backend is guaranteed to land on a CTF event
 * boundary. This lets ztracer_ram_fill_level() measure the exact amount
 * of data written, even if the last captured event happens to end in
 * zero bytes.
 *
 * @param buf  RAM tracing buffer.
 * @param size Size of buf, in bytes.
 */
void ztracer_ram_reset_and_sentinel_fill(uint8_t *buf, uint32_t size);

/**
 * @brief Measure how many bytes of the RAM tracing buffer hold real data.
 *
 * Scans backward from the end of the buffer for the boundary between
 * captured CTF data and untouched buffer space. Uses an exact
 * sentinel-pattern scan when ztracer_ram_sentinel_active is true, or a
 * legacy last-non-zero-byte scan otherwise.
 *
 * @param buf  RAM tracing buffer.
 * @param size Size of buf, in bytes.
 * @return Number of bytes written since the last reset.
 */
uint32_t ztracer_ram_fill_level(const uint8_t *buf, uint32_t size);

#endif /* CONFIG_TRACING_BACKEND_RAM */

/**
 * @brief Initialize the zTracer probe module.
 *
 * Resets all internal state. Does not start the monitor thread.
 *
 * @return 0 on success.
 */
int ztracer_probe_mod_init(void);

/**
 * @brief Start the probe's monitor thread.
 *
 * @return 0 on success, -EALREADY if the monitor thread is already running.
 */
int ztracer_probe_mod_start(void);

/**
 * @brief Stop the probe's monitor thread.
 *
 * Blocks until the monitor thread has exited. Safe to call when the
 * monitor thread is not running.
 */
void ztracer_probe_mod_stop(void);

/**
 * @brief One-shot callback invoked when CPU load crosses a threshold.
 *
 * Invoked from the monitor thread context at most once per registered
 * threshold.
 *
 * @param load_x10 CPU load in 0.1% units at the time of crossing
 *                 (e.g. 823 = 82.3%).
 */
typedef void (*ztracer_probe_mod_threshold_cb_t)(uint32_t load_x10);

/**
 * @brief Register a one-shot callback for a CPU load threshold crossing.
 *
 * @param threshold_x10 Load threshold in 0.1% units (e.g. 800 = 80.0%).
 * @param cb             Callback to invoke on crossing, or NULL to clear
 *                        the current registration.
 * @return 0 on success.
 */
int ztracer_probe_mod_set_load_threshold(uint32_t threshold_x10,
					 ztracer_probe_mod_threshold_cb_t cb);

/**
 * @brief Notify the shell layer that tracing has just stopped.
 *
 * Latches the stop timestamp used by the trace_status shell command's
 * "time taken" field. Only compiled when CONFIG_ZTRACER_SHELL=y; a no-op
 * inline stub is provided otherwise so callers can invoke it
 * unconditionally.
 */
#if defined(CONFIG_ZTRACER_SHELL)
void ztracer_notify_trace_stopped(void);
#else
static inline void ztracer_notify_trace_stopped(void)
{
}
#endif

#ifdef __cplusplus
}
#endif

#endif /* ZTRACER_PROBE_MOD_H */