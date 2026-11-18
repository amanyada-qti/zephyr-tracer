/* SPDX-License-Identifier: Apache-2.0
 *
 * @file ztracer_fp_walk.h
 * @brief Architecture-portable frame-pointer chain walking primitives.
 *
 * Supports ARM64 (x29 as FP, 16-byte frame record) and AArch32 A32 (r11 as FP,
 * 8-byte frame record, same fp[0]/fp[1] layout as ARM64).  On other architectures
 * ZT_HAVE_FP_WALK is 0 and all macros are absent.
 * Full technical record, disassembly evidence and re-verification procedure:
 *   docs/ztracer-integration/32BIT_FRAME_POINTER.md
 */

#ifndef ZTRACER_FP_WALK_H
#define ZTRACER_FP_WALK_H

#include <zephyr/kernel.h>
#include <zephyr/linker/linker-defs.h>  /* __text_region_start, __text_region_end */
#include <stdint.h>
#include <stdbool.h>

/* ── Architecture detection ──────────────────────────────────────────────── */
#if defined(CONFIG_ARM64) || defined(CONFIG_ARM)
#  define ZT_HAVE_FP_WALK 1
#else
#  define ZT_HAVE_FP_WALK 0
#endif

#if ZT_HAVE_FP_WALK

/* ── Valid frame-pointer range (coarse, VM or SRAM window) ───────────────── */
#if defined(CONFIG_MMU)
/* Stacks live at virtual addresses on MMU-enabled targets. */
#define ZT_RAM_LO  ((uintptr_t)CONFIG_KERNEL_VM_BASE)
#define ZT_RAM_HI  ((uintptr_t)CONFIG_KERNEL_VM_BASE + \
                    (uintptr_t)CONFIG_KERNEL_VM_SIZE)
#else
/* No MMU: use the physical SRAM range. CONFIG_SRAM_SIZE is in KB. */
#define ZT_RAM_LO  ((uintptr_t)CONFIG_SRAM_BASE_ADDRESS)
#define ZT_RAM_HI  ((uintptr_t)CONFIG_SRAM_BASE_ADDRESS + \
                    ((uintptr_t)CONFIG_SRAM_SIZE * 1024U))
#endif

/* ── Architecture-specific types and accessors ───────────────────────────── */
#if defined(CONFIG_ARM64)
/* AAPCS64: x29 is the frame pointer; frame record is 16 bytes.
 *   fp[0] = caller's FP
 *   fp[1] = caller's LR
 */
typedef uint64_t zt_fpword_t;
#define ZT_FP_IDX_FP        0
#define ZT_FP_IDX_LR        1
#define ZT_FP_SELF()        ((zt_fpword_t *)__builtin_frame_address(0))
#define ZT_FP_NEXT(fp)      ((zt_fpword_t *)(uintptr_t)((fp)[ZT_FP_IDX_FP]))
#define ZT_FP_LR(fp)        ((uintptr_t)((fp)[ZT_FP_IDX_LR]))
#define ZT_TCB_FP(t)        ((zt_fpword_t *)(uintptr_t)((t)->callee_saved.x29))
#define ZT_LR_ALIGN_MASK    3U   /* A64: 4-byte aligned */

#elif defined(CONFIG_ARM)
/* AAPCS32 / A32 encoding: r11 is the frame pointer; frame record is 8 bytes.
 * Layout confirmed by disassembly — see 32BIT_FRAME_POINTER.md §4.
 *   push {r4-r11, lr} + add r11, sp, #28
 *   [r11+0] = old r11 (caller FP), [r11+4] = lr (return address)
 */
typedef uint32_t zt_fpword_t;
#define ZT_FP_IDX_FP        0    /* [r11 + 0] = caller's saved r11 */
#define ZT_FP_IDX_LR        1    /* [r11 + 4] = lr (return address) */
#define ZT_FP_SELF()        ((zt_fpword_t *)__builtin_frame_address(0))
#define ZT_FP_NEXT(fp)      ((zt_fpword_t *)(uintptr_t)((fp)[ZT_FP_IDX_FP]))
#define ZT_FP_LR(fp)        ((uintptr_t)((fp)[ZT_FP_IDX_LR]))
#define ZT_TCB_FP(t)        ((zt_fpword_t *)(uintptr_t)((t)->callee_saved.v8))
#define ZT_LR_ALIGN_MASK    1U   /* A32/T32 interworking: bit0 = Thumb */
#endif /* CONFIG_ARM64 / CONFIG_ARM */

/* ── Plausibility tests ──────────────────────────────────────────────────── */

/*
 * zt_fp_valid() — coarse address-window check.
 *
 * Returns true if fp points into the valid stack/heap VM range.
 * This is a fast pre-filter; use zt_fp_in_stack() for the tight check.
 */
static inline bool zt_fp_valid(const zt_fpword_t *fp)
{
	uintptr_t a = (uintptr_t)fp;

	return (fp != NULL) && (a >= ZT_RAM_LO) && (a < ZT_RAM_HI);
}

/*
 * zt_fp_in_stack() — tight per-thread stack bounds check.
 *
 * Returns true if fp lies inside the target thread's own stack.
 * Requires CONFIG_THREAD_STACK_INFO=y (selected by ZTRACER_FP_WALK).
 *
 * This is tighter than zt_fp_valid() and prevents reading another thread's
 * stack or an unmapped page that happens to be inside the VM window.
 */
static inline bool zt_fp_in_stack(const zt_fpword_t *fp,
				   const struct k_thread *thread)
{
	uintptr_t a     = (uintptr_t)fp;
	uintptr_t start = (uintptr_t)thread->stack_info.start;
	uintptr_t end   = start + (uintptr_t)thread->stack_info.size;

	return (a >= start) && (a < end);
}

/*
 * zt_ra_in_text() — return-address code-region check.
 *
 * Returns true if lr points into the kernel's text region.
 * Rejects garbage values and stale pointers that happen to be in the
 * address window but do not correspond to real code.
 */
static inline bool zt_ra_in_text(uintptr_t lr)
{
	return (lr >= (uintptr_t)__text_region_start) &&
	       (lr <  (uintptr_t)__text_region_end);
}

/*
 * zt_fp_increasing() — monotonic frame-pointer check.
 *
 * Returns true if fp is strictly higher than last_fp.
 * A non-increasing FP means the chain is corrupt or has looped.
 * Pass last_fp = NULL for the first frame (always passes).
 */
static inline bool zt_fp_increasing(const zt_fpword_t *fp,
				     const zt_fpword_t *last_fp)
{
	return (last_fp == NULL) || ((uintptr_t)fp > (uintptr_t)last_fp);
}

/*
 * zt_lr_valid() — return-address alignment check.
 *
 * Returns true if lr looks like a valid return address (non-zero, aligned).
 * This is a fast pre-filter before zt_ra_in_text().
 */
static inline bool zt_lr_valid(uintptr_t lr)
{
	return (lr != 0U) && ((lr & ZT_LR_ALIGN_MASK) == 0U);
}

#endif /* ZT_HAVE_FP_WALK */

#endif /* ZTRACER_FP_WALK_H */