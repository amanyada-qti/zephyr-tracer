/*
 * SPDX-License-Identifier: Apache-2.0
 *
 * @file dummy_sensor.c
 * @brief Dummy Sensor Module — simulates sensor hub (DEMO ONLY)
 *
 * sns_poll [stack=512B, prio=8]:
 *   2ms CPU burn / 100ms period -> ~2% CPU load (lightest)
 *   3x64B slab sensor readings, held 80ms
 *
 * sns_proc [stack=1152B, prio=8]:
 *   5ms CPU burn / 100ms period -> ~5% CPU load
 *   128B heap fused output, held 80ms
 *
 * Auto-starts via SYS_INIT(APPLICATION, 54).
 * Zero dependency on ztracer_probe or zephyr_app_profiler.
 */

#include "dummy_sensor.h"
#include <zephyr/kernel.h>
#include <zephyr/init.h>
#include <string.h>

K_MEM_SLAB_DEFINE(sns_slab, 64U, 8U, 4U);

K_THREAD_STACK_DEFINE(sns_poll_stack, 512);
K_THREAD_STACK_DEFINE(sns_proc_stack, 1152);

static struct k_thread sns_poll_tcb;
static struct k_thread sns_proc_tcb;
static k_tid_t         sns_poll_tid;
static k_tid_t         sns_proc_tid;
static volatile bool   sns_running;

static void sns_poll_fn(void *p1, void *p2, void *p3)
{
	ARG_UNUSED(p1); ARG_UNUSED(p2); ARG_UNUSED(p3);
	while (sns_running) {
		k_busy_wait(2000U);
		void    *readings[3];
		uint32_t allocated = 0U;
		uint32_t i;
		for (i = 0U; i < 3U; i++) {
			readings[i] = NULL;
			if (k_mem_slab_alloc(&sns_slab, &readings[i], K_NO_WAIT) == 0) {
				memset(readings[i], (int)(0x50U | i), 64U);
				allocated++;
			}
		}
		k_sleep(K_MSEC(80));
		for (i = 0U; i < allocated; i++) {
			if (readings[i] != NULL) {
				k_mem_slab_free(&sns_slab, readings[i]);
				readings[i] = NULL;
			}
		}
		k_sleep(K_MSEC(18));
	}
}

static void sns_proc_fn(void *p1, void *p2, void *p3)
{
	ARG_UNUSED(p1); ARG_UNUSED(p2); ARG_UNUSED(p3);
	k_sleep(K_MSEC(10));

	uint32_t alloc_count = 0U;

	while (sns_running) {
		k_busy_wait(5000U);
		uint8_t *fused = (uint8_t *)k_malloc(128U);
		if (fused != NULL) {
			memset(fused, 0x5FU, 128U);
			k_sleep(K_MSEC(80));

			alloc_count++;
			/* Memory leak simulation: every 10th allocation is not freed.
			 * Visible in the Heap Profiler Leak Report as growing
			 * outstanding bytes for the sns_proc thread.
			 */
			if ((alloc_count % 10U) != 0U) {
				k_free(fused);
			}
		} else {
			k_sleep(K_MSEC(80));
		}
		k_sleep(K_MSEC(5));
	}
}

static int dummy_sensor_init(void)
{
	sns_running = true;

	sns_poll_tid = k_thread_create(
		&sns_poll_tcb, sns_poll_stack,
		K_THREAD_STACK_SIZEOF(sns_poll_stack),
		sns_poll_fn, NULL, NULL, NULL, 8, 0, K_NO_WAIT);
	k_thread_name_set(sns_poll_tid, "sns_poll");

	sns_proc_tid = k_thread_create(
		&sns_proc_tcb, sns_proc_stack,
		K_THREAD_STACK_SIZEOF(sns_proc_stack),
		sns_proc_fn, NULL, NULL, NULL, 8, 0, K_NO_WAIT);
	k_thread_name_set(sns_proc_tid, "sns_proc");

	return 0;
}

SYS_INIT(dummy_sensor_init, APPLICATION, 54);
