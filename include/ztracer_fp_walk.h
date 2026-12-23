// Copyright (c) 2024 Qualcomm Innovation Center, Inc. All rights reserved.
// SPDX-License-Identifier: BSD-3-Clause-Clear

/**
 * @file ztracer_fp_walk.h
 * @brief Architecture-portable frame-pointer chain walking primitives.
 *
 * Supports ARM64 (x29 frame pointer, 16-byte frame record) and AArch32 A32
 * (r11 frame pointer, 8-byte frame record). On other architectures,
 * ZT_HAVE_FP_WALK is 0 and none of the macros below are defined.
 */

#ifndef ZTRACER_FP_WALK_H
#define ZTRACER_FP_WALK_H

#include <zephyr/kernel.h>
#include <zephyr/linker/linker-defs.h>
#include <stdint.h>
#include <stdbool.h>

/** @brief Set to 1 when frame-pointer walking is supported on this arch. */
#if defined(CONFIG_ARM64) || defined(CONFIG_ARM)
#  define ZT_HAVE_FP_WALK 1
#else
#  define ZT_HAVE_FP_WALK 0
#endif

#if ZT_HAVE_FP_WALK

#if defined(CONFIG_MMU)
/** @brief Lower bound of the valid frame-pointer address window (MMU). */
#define ZT_RAM_LO  ((uintptr_t)CONFIG_KERNEL_VM_BASE)
/** @brief Upper bound of the valid frame-pointer address window (MMU). */
#define ZT_RAM_HI  ((uintptr_t)CONFIG_KERNEL_VM_BASE + \
                    (uintptr_t)CONFIG_KERNEL_VM_SIZE)
#else
/** @brief Lower bound of the valid frame-pointer address window (no MMU). */
#define ZT_RAM_LO  ((uintptr_t)CONFIG_SRAM_BASE_ADDRESS)
/** @brief Upper bound of the valid frame-pointer address window (no MMU). */
#define ZT_RAM_HI  ((uintptr_t)CONFIG_SRAM_BASE_ADDRESS + \
                    ((uintptr_t)CONFIG_SRAM_SIZE * 1024U))
#endif

#if defined(CONFIG_ARM64)
/** @brief Word size of one frame-pointer chain entry on this architecture. */
typedef uint64_t zt_fpword_t;
/** @brief Index of the caller's frame pointer within a frame record. */
#define ZT_FP_IDX_FP        0
/** @brief Index of the caller's return address within a frame record. */
#define ZT_FP_IDX_LR        1
/** @brief Capture the current function's own frame pointer. */
#define ZT_FP_SELF()        ((zt_fpword_t *)__builtin_frame_address(0))
/** @brief Follow the frame-pointer chain to the caller's frame. */
#define ZT_FP_NEXT(fp)      ((zt_fpword_t *)(uintptr_t)((fp)[ZT_FP_IDX_FP]))
/** @brief Read the return address stored in a frame record. */
#define ZT_FP_LR(fp)        ((uintptr_t)((fp)[ZT_FP_IDX_LR]))
/** @brief Read the saved frame pointer from a suspended thread's TCB. */
#define ZT_TCB_FP(t)        ((zt_fpword_t *)(uintptr_t)((t)->callee_saved.x29))
/** @brief Required address alignment for a valid return address. */
#define ZT_LR_ALIGN_MASK    3U

#elif defined(CONFIG_ARM)
/** @brief Word size of one frame-pointer chain entry on this architecture. */
typedef uint32_t zt_fpword_t;
/** @brief Index of the caller's frame pointer within a frame record. */
#define ZT_FP_IDX_FP        0
/** @brief Index of the caller's return address within a frame record. */
#define ZT_FP_IDX_LR        1
/** @brief Capture the current function's own frame pointer. */
#define ZT_FP_SELF()        ((zt_fpword_t *)__builtin_frame_address(0))
/** @brief Follow the frame-pointer chain to the caller's frame. */
#define ZT_FP_NEXT(fp)      ((zt_fpword_t *)(uintptr_t)((fp)[ZT_FP_IDX_FP]))
/** @brief Read the return address stored in a frame record. */
#define ZT_FP_LR(fp)        ((uintptr_t)((fp)[ZT_FP_IDX_LR]))
/** @brief Read the saved frame pointer from a suspended thread's TCB. */
#define ZT_TCB_FP(t)        ((zt_fpword_t *)(uintptr_t)((t)->callee_saved.v8))
/** @brief Required address alignment for a valid return address. */
#define ZT_LR_ALIGN_MASK    1U
#endif /* CONFIG_ARM64 / CONFIG_ARM */

/**
 * @brief Check that a frame pointer lies within the valid RAM/VM window.
 *
 * Fast pre-filter; use zt_fp_in_stack() for a tighter, per-thread check.
 *
 * @param fp Candidate frame pointer.
 * @return true if fp is non-NULL and inside the valid address window.
 */
static inline bool zt_fp_valid(const zt_fpword_t *fp)
{
	uintptr_t a = (uintptr_t)fp;

	return (fp != NULL) && (a >= ZT_RAM_LO) && (a < ZT_RAM_HI);
}

/**
 * @brief Check that a frame pointer lies within a specific thread's stack.
 *
 * Requires CONFIG_THREAD_STACK_INFO=y.
 *
 * @param fp     Candidate frame pointer.
 * @param thread Thread whose stack bounds to check against.
 * @return true if fp lies within thread's stack.
 */
static inline bool zt_fp_in_stack(const zt_fpword_t *fp,
				   const struct k_thread *thread)
{
	uintptr_t a     = (uintptr_t)fp;
	uintptr_t start = (uintptr_t)thread->stack_info.start;
	uintptr_t end   = start + (uintptr_t)thread->stack_info.size;

	return (a >= start) && (a < end);
}

/**
 * @brief Check that a return address lies within the kernel's text region.
 *
 * @param lr Candidate return address.
 * @return true if lr lies within __text_region_start/_end.
 */
static inline bool zt_ra_in_text(uintptr_t lr)
{
	return (lr >= (uintptr_t)__text_region_start) &&
	       (lr <  (uintptr_t)__text_region_end);
}

/**
 * @brief Check that a frame pointer is strictly higher than the previous one.
 *
 * Detects a corrupt or looping frame-pointer chain.
 *
 * @param fp      Current frame pointer.
 * @param last_fp Previous frame pointer, or NULL for the first frame.
 * @return true if fp is a valid next step in the chain.
 */
static inline bool zt_fp_increasing(const zt_fpword_t *fp,
				     const zt_fpword_t *last_fp)
{
	return (last_fp == NULL) || ((uintptr_t)fp > (uintptr_t)last_fp);
}

/**
 * @brief Check that a return address is non-zero and correctly aligned.
 *
 * Fast pre-filter before zt_ra_in_text().
 *
 * @param lr Candidate return address.
 * @return true if lr looks like a plausible return address.
 */
static inline bool zt_lr_valid(uintptr_t lr)
{
	return (lr != 0U) && ((lr & ZT_LR_ALIGN_MASK) == 0U);
}

#endif /* ZT_HAVE_FP_WALK */

#endif /* ZTRACER_FP_WALK_H */