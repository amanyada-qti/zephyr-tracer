// Copyright (c) 2024 Qualcomm Innovation Center, Inc. All rights reserved.
// SPDX-License-Identifier: BSD-3-Clause-Clear

/*
 *
 * @file dummy_apps.c
 * @brief Dummy Apps launcher — starts all enabled dummy modules (DEMO ONLY)
 *
 * dummy_apps_start() is called from main() — same pattern as
 * zephyr_app_profiler_start(). This ensures threads are created AFTER
 * the kernel is fully initialized, so the Zephyr SMP scheduler distributes
 * them correctly across both CPUs.
 *
 * Thread distribution (no CPU pinning needed):
 *   - First thread created → CPU 1 picks it up (CPU 1 is idle)
 *   - Remaining threads wait in ready queue
 *   - main() calls k_sleep() → CPU 0 picks up waiting threads
 *   - cam_capture (150ms busy) and disp_render (200ms busy) act as anchors
 *     that keep their respective CPUs occupied, forcing other threads to
 *     distribute across both CPUs
 */

#include "dummy_apps.h"
#include <zephyr/kernel.h>

/* Forward declarations of each module's start function */
#if defined(CONFIG_DUMMY_CAMERA_ENABLED)
void dummy_camera_start(void);
#endif

#if defined(CONFIG_DUMMY_AUDIO_ENABLED)
void dummy_audio_start(void);
#endif

#if defined(CONFIG_DUMMY_NETWORK_ENABLED)
void dummy_network_start(void);
#endif

#if defined(CONFIG_DUMMY_DISPLAY_ENABLED)
void dummy_display_start(void);
#endif

#if defined(CONFIG_DUMMY_SENSOR_ENABLED)
void dummy_sensor_start(void);
#endif

void dummy_apps_start(void)
{
	/*
	 * Creation order matters for CPU distribution:
	 *   1. cam_capture (150ms anchor) → CPU 1 picks it up immediately
	 *   2. disp_render (200ms anchor) → CPU 1 busy → waits for CPU 0
	 *   3. Short-period threads → distribute across whichever CPU is free
	 *
	 * After main() calls k_sleep(), CPU 0 picks up the waiting threads.
	 * cam_capture on CPU 1 and disp_render on CPU 0 act as anchors.
	 */
#if defined(CONFIG_DUMMY_CAMERA_ENABLED)
	dummy_camera_start();    /* cam_capture (150ms) → CPU 1 anchor */
#endif

#if defined(CONFIG_DUMMY_DISPLAY_ENABLED)
	dummy_display_start();   /* disp_render (200ms) → CPU 0 anchor after sleep */
#endif

#if defined(CONFIG_DUMMY_AUDIO_ENABLED)
	dummy_audio_start();     /* aud_decoder + aud_mixer (short period) */
#endif

#if defined(CONFIG_DUMMY_NETWORK_ENABLED)
	dummy_network_start();   /* net_rx + net_tx (bursty) */
#endif

#if defined(CONFIG_DUMMY_SENSOR_ENABLED)
	dummy_sensor_start();    /* sns_poll + sns_proc (lightest) */
#endif
}
