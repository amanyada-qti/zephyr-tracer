/*
 * SPDX-License-Identifier: Apache-2.0
 *
 * @file dummy_audio.c
 * @brief Dummy Audio Module — simulates audio codec pipeline (DEMO ONLY)
 *
 * aud_decoder [stack=1280B, prio=5]:
 *   4ms CPU burn / 20ms period -> ~20% CPU load (50Hz)
 *   1x512B slab audio frame, held 15ms
 *
 * aud_mixer [stack=896B, prio=5]:
 *   2ms CPU burn / 20ms period -> ~10% CPU load
 *   256B heap mix buffer, held 15ms
 *
 * Auto-starts via SYS_INIT(APPLICATION, 51).
 * Zero dependency on ztracer_probe or zephyr_app_profiler.
 */

#include "dummy_audio.h"
#include <zephyr/kernel.h>
#include <zephyr/init.h>
#include <string.h>

K_MEM_SLAB_DEFINE(aud_slab, 512U, 4U, 4U);

K_THREAD_STACK_DEFINE(aud_decoder_stack, 1280);
K_THREAD_STACK_DEFINE(aud_mixer_stack, 896);

static struct k_thread aud_decoder_tcb;
static struct k_thread aud_mixer_tcb;
static k_tid_t         aud_decoder_tid;
static k_tid_t         aud_mixer_tid;
static volatile bool   aud_running;

static void aud_decoder_fn(void *p1, void *p2, void *p3)
{
	ARG_UNUSED(p1); ARG_UNUSED(p2); ARG_UNUSED(p3);
	while (aud_running) {
		k_busy_wait(4000U);
		void *audio_frame = NULL;
		if (k_mem_slab_alloc(&aud_slab, &audio_frame, K_NO_WAIT) == 0) {
			memset(audio_frame, 0xADU, 512U);
			k_sleep(K_MSEC(15));
			k_mem_slab_free(&aud_slab, audio_frame);
		} else {
			k_sleep(K_MSEC(15));
		}
		k_sleep(K_MSEC(1));
	}
}

static void aud_mixer_fn(void *p1, void *p2, void *p3)
{
	ARG_UNUSED(p1); ARG_UNUSED(p2); ARG_UNUSED(p3);
	k_sleep(K_MSEC(2));
	while (aud_running) {
		k_busy_wait(2000U);
		uint8_t *mix_buf = (uint8_t *)k_malloc(256U);
		if (mix_buf != NULL) {
			memset(mix_buf, 0xA5U, 256U);
			k_sleep(K_MSEC(15));
			k_free(mix_buf);
		} else {
			k_sleep(K_MSEC(15));
		}
		k_sleep(K_MSEC(3));
	}
}

static int dummy_audio_init(void)
{
	aud_running = true;

	aud_decoder_tid = k_thread_create(
		&aud_decoder_tcb, aud_decoder_stack,
		K_THREAD_STACK_SIZEOF(aud_decoder_stack),
		aud_decoder_fn, NULL, NULL, NULL, 5, 0, K_NO_WAIT);
	k_thread_name_set(aud_decoder_tid, "aud_decoder");

	aud_mixer_tid = k_thread_create(
		&aud_mixer_tcb, aud_mixer_stack,
		K_THREAD_STACK_SIZEOF(aud_mixer_stack),
		aud_mixer_fn, NULL, NULL, NULL, 5, 0, K_NO_WAIT);
	k_thread_name_set(aud_mixer_tid, "aud_mixer");

	return 0;
}

SYS_INIT(dummy_audio_init, APPLICATION, 51);
