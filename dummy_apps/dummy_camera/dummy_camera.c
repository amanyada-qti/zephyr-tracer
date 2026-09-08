/*
 * SPDX-License-Identifier: Apache-2.0
 *
 * @file dummy_camera.c
 * @brief Dummy Camera Module — simulates full 4K ISP + H.264 encoding pipeline (DEMO ONLY)
 *
 * Models a Qualcomm-style embedded camera pipeline running at 30fps (33ms frame period).
 * Three pipeline stages run as separate threads, mimicking real SoC camera architecture:
 *
 *   cam_capture  [stack=2048B, prio=5]:
 *     Sensor readout + Bayer demosaic + AWB/AE/AF statistics
 *     20ms CPU burn / 33ms period -> ~60% CPU load
 *     4KB heap raw Bayer frame buffer, held 10ms (DMA transfer simulation)
 *
 *   cam_isp      [stack=2048B, prio=5]:
 *     3D Noise Reduction (3DNR) + sharpening + Color Correction Matrix + tone mapping
 *     15ms CPU burn / 33ms period -> ~45% CPU load
 *     4x256B slab ISP metadata blocks + 2KB heap YUV output frame, held 10ms
 *
 *   cam_encoder  [stack=2048B, prio=5]:
 *     H.264 real-time encoding: motion estimation + DCT + entropy coding
 *     18ms CPU burn / 33ms period -> ~54% CPU load
 *     8KB heap encoded bitstream buffer (largest single alloc in system), held 12ms
 *
 * Combined camera CPU across 3 threads: ~160% -> ~80% per core on 2-core SMP.
 * Peak memory: 4096 + (4x256 + 2048) + 8192 = ~15KB (10x increase vs old module).
 *
 * Real-life justification:
 *   - Bayer demosaic at 1080p on ARM Cortex-A53: ~20ms/frame (no HW accelerator)
 *   - 3DNR (temporal + spatial NR): ~15ms/frame (most expensive ISP stage)
 *   - H.264 encoding at 1080p30 on ARM Cortex-A53: ~18ms/frame (software encode)
 *   These numbers are consistent with embedded camera benchmarks on Cortex-A53 @ 1.2GHz.
 *
 * Auto-starts via SYS_INIT(APPLICATION, 50).
 * Zero dependency on ztracer_probe or zephyr_app_profiler.
 */

#include "dummy_camera.h"
#include <zephyr/kernel.h>
#include <zephyr/init.h>
#include <string.h>

/*
 * ISP metadata slab: 256B blocks x 8 slots = 2048B total.
 * Increased from 128B x 8 to 256B x 8 to hold full ISP stats
 * (histogram, AWB stats, AF stats, 3DNR motion vectors).
 */
K_MEM_SLAB_DEFINE(cam_slab, 256U, 8U, 4U);

/* ── Thread stacks ─────────────────────────────────────────────────────────
 * All three pipeline stages use 2048B stacks.
 * cam_capture: increased from 1536B — demosaic needs more local state.
 * cam_isp:     unchanged at 2048B.
 * cam_encoder: new thread, 2048B for H.264 encoding state.
 */
K_THREAD_STACK_DEFINE(cam_capture_stack, 2048);
K_THREAD_STACK_DEFINE(cam_isp_stack,     2048);
K_THREAD_STACK_DEFINE(cam_encoder_stack, 2048);

static struct k_thread cam_capture_tcb;
static struct k_thread cam_isp_tcb;
static struct k_thread cam_encoder_tcb;

static k_tid_t cam_capture_tid;
static k_tid_t cam_isp_tid;
static k_tid_t cam_encoder_tid;

static volatile bool cam_running;

/* ═══════════════════════════════════════════════════════════════════════════
 * cam_capture_fn — Stage 1: Sensor Readout + Bayer Demosaic + AWB/AE/AF
 *
 * Real scenario:
 *   At 30fps (33ms frame period), the sensor outputs a raw Bayer frame.
 *   The CPU must:
 *     1. Trigger sensor readout via I2C/MIPI CSI-2 (minimal CPU, ~1ms)
 *     2. Run Bayer demosaic (bilinear or MHC) on downscaled 1080p: ~12ms
 *     3. Compute AWB statistics (gray world / white patch): ~3ms
 *     4. Compute AE histogram + exposure update: ~2ms
 *     5. Run PDAF/contrast AF statistics: ~2ms
 *   Total CPU: ~20ms per 33ms frame = 60.6% CPU load
 *
 * Memory:
 *   4KB raw Bayer frame buffer — holds the downscaled raw sensor output
 *   while it is DMA-transferred to the ISP stage (10ms hold).
 * ═══════════════════════════════════════════════════════════════════════════
 */
static void cam_capture_fn(void *p1, void *p2, void *p3)
{
	ARG_UNUSED(p1); ARG_UNUSED(p2); ARG_UNUSED(p3);

	while (cam_running) {
		/*
		 * 20ms CPU burn:
		 *   Bayer demosaic (~12ms) + AWB stats (~3ms) +
		 *   AE histogram (~2ms) + AF stats (~2ms) + CSI-2 overhead (~1ms)
		 */
		k_busy_wait(20000U);

		/* Allocate 4KB raw Bayer frame buffer (downscaled 1080p raw) */
		uint8_t *raw_frame = (uint8_t *)k_malloc(4096U);
		if (raw_frame != NULL) {
			/*
			 * 0xCA pattern = "CAmera raw" marker.
			 * Simulates Bayer RGGB pattern written by sensor DMA.
			 */
			memset(raw_frame, 0xCAU, 4096U);
			/* 10ms: DMA transfer of raw frame to ISP pipeline */
			k_sleep(K_MSEC(10));
			k_free(raw_frame);
		} else {
			k_sleep(K_MSEC(10));
		}

		/* 3ms frame sync padding to maintain 33ms period */
		k_sleep(K_MSEC(3));
		/*
		 * Effective period: 20ms busy + 10ms sleep + 3ms sleep = 33ms
		 * CPU load: 20 / 33 = ~60.6%
		 */
	}
}

/* ═══════════════════════════════════════════════════════════════════════════
 * cam_isp_fn — Stage 2: 3DNR + Sharpening + CCM + Tone Mapping
 *
 * Real scenario:
 *   Processes the demosaiced frame through the full ISP pipeline:
 *     1. 3D Noise Reduction (temporal + spatial): ~8ms
 *        — Most expensive stage: compares current frame with previous
 *          frame (temporal NR) + applies spatial bilateral filter.
 *     2. Edge enhancement / sharpening (unsharp mask): ~3ms
 *     3. Color Correction Matrix (3x3 CCM): ~2ms
 *     4. Tone mapping / gamma correction: ~2ms
 *   Total CPU: ~15ms per 33ms frame = 45.5% CPU load
 *
 * Memory:
 *   4x256B slab blocks — ISP metadata: motion vectors, NR coefficients,
 *     AWB gains, CCM matrix (256B each = 1024B total)
 *   2KB heap YUV output frame — NV12 format output to encoder
 * ═══════════════════════════════════════════════════════════════════════════
 */
static void cam_isp_fn(void *p1, void *p2, void *p3)
{
	ARG_UNUSED(p1); ARG_UNUSED(p2); ARG_UNUSED(p3);

	/* 5ms pipeline offset: ISP starts after capture has raw data ready */
	k_sleep(K_MSEC(5));

	while (cam_running) {
		/*
		 * 15ms CPU burn:
		 *   3DNR temporal+spatial (~8ms) + sharpening (~3ms) +
		 *   CCM (~2ms) + tone mapping/gamma (~2ms)
		 */
		k_busy_wait(15000U);

		/* Allocate 4x256B slab blocks for ISP metadata */
		void    *meta[4];
		uint32_t allocated = 0U;
		uint32_t i;

		for (i = 0U; i < 4U; i++) {
			meta[i] = NULL;
			if (k_mem_slab_alloc(&cam_slab, &meta[i], K_NO_WAIT) == 0) {
				/*
				 * Each block holds different ISP metadata:
				 *   meta[0]: 3DNR motion vectors (0xA0)
				 *   meta[1]: NR coefficients + AWB gains (0xA1)
				 *   meta[2]: CCM 3x3 matrix + offsets (0xA2)
				 *   meta[3]: Tone map LUT + gamma table (0xA3)
				 */
				memset(meta[i], (int)(0xA0U | i), 256U);
				allocated++;
			}
		}

		/* Allocate 2KB YUV NV12 output frame (goes to encoder) */
		uint8_t *yuv_frame = (uint8_t *)k_malloc(2048U);
		if (yuv_frame != NULL) {
			/* 0xCB = "Camera Bayer-processed" output marker */
			memset(yuv_frame, 0xCBU, 2048U);
		}

		/* 10ms: hold while encoder reads the YUV frame */
		k_sleep(K_MSEC(10));

		/* Free ISP metadata slab blocks */
		for (i = 0U; i < allocated; i++) {
			if (meta[i] != NULL) {
				k_mem_slab_free(&cam_slab, meta[i]);
				meta[i] = NULL;
			}
		}

		/* Free YUV output frame */
		k_free(yuv_frame);

		/* 8ms padding to maintain 33ms period */
		k_sleep(K_MSEC(8));
		/*
		 * Effective period: 15ms busy + 10ms sleep + 8ms sleep = 33ms
		 * CPU load: 15 / 33 = ~45.5%
		 */
	}
}

/* ═══════════════════════════════════════════════════════════════════════════
 * cam_encoder_fn — Stage 3: H.264 Real-time Encoding
 *
 * Real scenario:
 *   Software H.264 encoding on ARM Cortex-A53 at 1080p30:
 *     1. Inter-frame motion estimation (block matching): ~10ms
 *        — Most expensive: searches 16x16 macroblocks for best match
 *          in reference frame. O(N^2) search over search window.
 *     2. DCT + quantization on residuals: ~4ms
 *     3. CABAC/CAVLC entropy coding: ~3ms
 *     4. Deblocking filter on reconstructed frame: ~1ms
 *   Total CPU: ~18ms per 33ms frame = 54.5% CPU load
 *
 * Memory:
 *   8KB heap encoded bitstream buffer — holds one complete H.264 NAL unit.
 *   This is the LARGEST single heap allocation in the entire dummy_apps
 *   system, making cam_encoder clearly visible in the heap chart.
 *   Held 12ms (simulates bitstream DMA write to storage/network).
 * ═══════════════════════════════════════════════════════════════════════════
 */
static void cam_encoder_fn(void *p1, void *p2, void *p3)
{
	ARG_UNUSED(p1); ARG_UNUSED(p2); ARG_UNUSED(p3);

	uint32_t frame_count = 0U;

	/* 10ms pipeline offset: encoder starts after ISP has YUV frame ready */
	k_sleep(K_MSEC(10));

	while (cam_running) {
		/*
		 * 18ms CPU burn:
		 *   Motion estimation (~10ms) + DCT+quant (~4ms) +
		 *   entropy coding (~3ms) + deblocking (~1ms)
		 */
		k_busy_wait(18000U);

		/*
		 * Allocate 8KB encoded bitstream buffer.
		 * 8KB = typical H.264 I-frame or P-frame NAL unit at 1080p30
		 * with medium quality (QP=28). I-frames are larger; P-frames
		 * smaller. 8KB is a realistic average.
		 *
		 * Alternating pattern: I-frame (0xCC) vs P-frame (0xCE)
		 * to simulate real H.264 GOP structure (IPPP...).
		 */
		uint8_t *bitstream = (uint8_t *)k_malloc(8192U);
		if (bitstream != NULL) {
			uint8_t nal_marker = ((frame_count % 30U) == 0U)
					     ? 0xCCU   /* I-frame every 30 frames (1 sec) */
					     : 0xCEU;  /* P-frame otherwise */
			memset(bitstream, (int)nal_marker, 8192U);

			/* 12ms: DMA write of bitstream to storage/network buffer */
			k_sleep(K_MSEC(12));
			k_free(bitstream);
		} else {
			k_sleep(K_MSEC(12));
		}

		frame_count++;

		/* 3ms padding to maintain 33ms period */
		k_sleep(K_MSEC(3));
		/*
		 * Effective period: 18ms busy + 12ms sleep + 3ms sleep = 33ms
		 * CPU load: 18 / 33 = ~54.5%
		 */
	}
}

/* ═══════════════════════════════════════════════════════════════════════════
 * dummy_camera_init — SYS_INIT entry point
 *
 * Creates all three pipeline threads at APPLICATION level, priority 5.
 * Priority 5 (higher than other dummy modules at prio 6-8) reflects the
 * real-world requirement that camera pipeline must not be preempted by
 * lower-priority subsystems to maintain 30fps without frame drops.
 *
 * Thread summary:
 *   cam_capture : 60.6% CPU, 4KB heap peak
 *   cam_isp     : 45.5% CPU, 1KB slab + 2KB heap peak
 *   cam_encoder : 54.5% CPU, 8KB heap peak (largest in system)
 *   Combined    : ~160% CPU across 2 cores -> ~80% per core average
 *   Peak memory : ~15KB (vs ~1.5KB in old module -> 10x increase)
 * ═══════════════════════════════════════════════════════════════════════════
 */
static int dummy_camera_init(void)
{
	cam_running = true;

	/* Stage 1: Sensor readout + Bayer demosaic + AWB/AE/AF */
	cam_capture_tid = k_thread_create(
		&cam_capture_tcb, cam_capture_stack,
		K_THREAD_STACK_SIZEOF(cam_capture_stack),
		cam_capture_fn, NULL, NULL, NULL, 5, 0, K_NO_WAIT);
	k_thread_name_set(cam_capture_tid, "cam_capture");

	/* Stage 2: 3DNR + sharpening + CCM + tone mapping */
	cam_isp_tid = k_thread_create(
		&cam_isp_tcb, cam_isp_stack,
		K_THREAD_STACK_SIZEOF(cam_isp_stack),
		cam_isp_fn, NULL, NULL, NULL, 5, 0, K_NO_WAIT);
	k_thread_name_set(cam_isp_tid, "cam_isp");

	/* Stage 3: H.264 real-time encoding (new — highest memory consumer) */
	cam_encoder_tid = k_thread_create(
		&cam_encoder_tcb, cam_encoder_stack,
		K_THREAD_STACK_SIZEOF(cam_encoder_stack),
		cam_encoder_fn, NULL, NULL, NULL, 5, 0, K_NO_WAIT);
	k_thread_name_set(cam_encoder_tid, "cam_encoder");

	return 0;
}

SYS_INIT(dummy_camera_init, APPLICATION, 50);
