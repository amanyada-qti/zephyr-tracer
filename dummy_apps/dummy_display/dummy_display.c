// Copyright (c) 2024 Qualcomm Innovation Center, Inc. All rights reserved.
// SPDX-License-Identifier: BSD-3-Clause-Clear

/*
 *
 * @file dummy_display.c
 * @brief Dummy Display Module — simulates frame renderer (DEMO ONLY)
 *
 * disp_render [stack=2560B, prio=6]:
 *   12ms CPU burn / 33ms period -> ~36% CPU load
 *   2KB heap framebuffer, held 25ms (largest single heap alloc)
 *
 * Auto-starts via SYS_INIT(APPLICATION, 53).
 * Zero dependency on ztracer_probe or zephyr_app_profiler.
 */

#include "dummy_display.h"
#include <zephyr/kernel.h>
#include <zephyr/init.h>
#include <string.h>

K_THREAD_STACK_DEFINE(disp_render_stack, 2560);

static struct k_thread disp_render_tcb;
static k_tid_t         disp_render_tid;
static volatile bool   disp_running;

static void disp_render_fn(void *p1, void *p2, void *p3)
{
	ARG_UNUSED(p1); ARG_UNUSED(p2); ARG_UNUSED(p3);
	uint32_t frame_count = 0U;
	while (disp_running) {
		k_busy_wait(12000U);
		uint8_t *fb = (uint8_t *)k_malloc(2048U);
		if (fb != NULL) {
			uint8_t pattern = (frame_count & 1U) ? 0xF0U : 0x0FU;
			memset(fb, (int)pattern, 2048U);
			k_sleep(K_MSEC(25));
			k_free(fb);
		} else {
			k_sleep(K_MSEC(25));
		}
		frame_count++;
		k_sleep(K_MSEC(1));
	}
}

static int dummy_display_init(void)
{
	disp_running = true;

	disp_render_tid = k_thread_create(
		&disp_render_tcb, disp_render_stack,
		K_THREAD_STACK_SIZEOF(disp_render_stack),
		disp_render_fn, NULL, NULL, NULL, 6, 0, K_NO_WAIT);
	k_thread_name_set(disp_render_tid, "disp_render");

	return 0;
}

SYS_INIT(dummy_display_init, APPLICATION, 53);
