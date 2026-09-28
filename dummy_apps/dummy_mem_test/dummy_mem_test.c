/*
 * SPDX-License-Identifier: Apache-2.0
 *
 * @file dummy_mem_test.c
 * @brief Dummy Memory Test Module — exact A/B/C/D Call-Chain Ledger analogy
 *
 * Author  : Aman Yadav <amanyada@qti.qualcomm.com>
 * FOR DEMO PURPOSES ONLY — delete dummy_apps/ after demo.
 *
 * ── Purpose ──────────────────────────────────────────────────────────────────
 *
 * This module provides a clean, deterministic surface for verifying the
 * Call-Chain Memory Ledger (Tab 3 of the Heap Profiler).  It implements the
 * canonical A→B→C→D analogy exactly, runs a bounded number of iterations,
 * and exposes a scenario selector so every edge case can be exercised by
 * changing a single #define and rebuilding.
 *
 * ── Call Chain ───────────────────────────────────────────────────────────────
 *
 *   z_thread_entry
 *     mem_test_fn
 *       mt_func_a  (A) — allocates p1 (10 B), passes ownership down, NO free
 *         mt_func_b  (B) — allocates p2 (15 B), frees own p2 on unwind
 *           mt_func_c  (C) — allocates p3 (20 B), frees own p3 on unwind
 *             mt_func_d  (D) — allocates p4 (5 B), frees own p4
 *                            — then frees A's p1 (cross-chain free ★)
 *
 * ── Scenario Selector ────────────────────────────────────────────────────────
 *
 *   MEM_TEST_SCENARIO = 1  (default)
 *     All 3 iterations: D frees p1 normally.
 *     Expected ledger: A outstanding=0, D released=45B (15 own + 30 of A) ↔
 *
 *   MEM_TEST_SCENARIO = 2
 *     No iteration frees p1 — pure leak.
 *     Expected ledger: A outstanding=30B ⚠, D released=15B (own only)
 *
 *   MEM_TEST_SCENARIO = 3
 *     Iteration 2 skips the free — one leak.
 *     Expected ledger: A outstanding=10B ⚠, D released=35B ↔
 *
 *   MEM_TEST_SCENARIO = 4
 *     Only iteration 1 frees p1 — two leaks.
 *     Expected ledger: A outstanding=20B ⚠, D released=25B ↔
 *
 * ── Expected Ledger (Scenario 1, 3 iterations) ───────────────────────────────
 *
 *   Node         Alloc(self)  Freed  OUTSTANDING  Released
 *   mt_func_a       30 B      30 B      0 B          0 B
 *   mt_func_b       45 B      45 B      0 B         45 B
 *   mt_func_c       60 B      60 B      0 B         60 B
 *   mt_func_d       15 B      15 B      0 B         45 B ↔  (15 own + 30 of A)
 *
 *   mt_func_d.Released > mt_func_d.Alloc(self) is the cross-chain fingerprint.
 *   mt_func_d.cross_frees will list 3 entries naming mt_func_a as owner.
 *
 * ── Verification ─────────────────────────────────────────────────────────────
 *
 *   python zTracer/tools/tid_coverage.py    zTracer/trace.txt
 *   python zTracer/tools/frame_pollution.py zTracer/trace.txt
 *   python zTracer/tools/size_frame_check.py zTracer/trace.txt build/.../zephyr.elf
 *
 *   In the UI: select thread root "mem_test", expand, verify the table above.
 *   Click mt_func_d -> detail panel must show 3 cross-chain free entries.
 */

#include "dummy_mem_test.h"
#include <zephyr/kernel.h>
#include <zephyr/init.h>
#include <string.h>

/* ── Tunables ────────────────────────────────────────────────────────────────
 *
 * MEM_TEST_ITERATIONS : how many times the A/B/C/D chain fires.
 *   3 is the recommended value — small enough to hand-verify, large enough
 *   to exercise the cross-chain free path and the scenario variants.
 *
 * MEM_TEST_SCENARIO   : which edge case to exercise (1–4, see file header).
 *
 * MEM_TEST_SIZE_*     : allocation sizes for each function.
 *   Kept distinct so size_frame_check.py can identify each level unambiguously.
 */
#define MEM_TEST_ITERATIONS   3U
#define MEM_TEST_SCENARIO     1U

/* Initial sleep before the first allocation.
 *
 * On a 2-CPU system the mem_test thread can start running on CPU1 immediately
 * after being created at SYS_INIT priority 56.  The probe is started at
 * SYS_INIT priority 90 (on CPU0) and sets module_running=true.  A 2000 ms
 * sleep guarantees the probe is fully up and the first k_thread_foreach()
 * interval has fired before any allocation is attempted.
 */
#define MEM_TEST_WARMUP_MS   2000U

/* Quiet gap between successive 3-iteration batches.
 *
 * The A/B/C/D chain is a one-shot workload: 3 iterations complete in
 * ~600 ms (3 × 200 ms).  If the trace capture starts after that window,
 * no allocations are visible in the ledger.
 *
 * Repeating the batch every MEM_TEST_BATCH_GAP_MS ensures that at least
 * one batch always falls inside any capture window of reasonable length
 * (default 46 s → ~5 batches guaranteed).
 *
 * The ledger numbers within a single batch remain small and hand-verifiable:
 *   Scenario 1: A alloc=30 freed=30 outstanding=0, D released=45 B
 * Use the UI time-range filter to isolate a single batch if needed.
 *
 * Set to 0 to run the batch only once (original one-shot behaviour).
 */
#define MEM_TEST_BATCH_GAP_MS  8000U

#define MEM_TEST_SIZE_A      10U   /* A allocates 10 B */
#define MEM_TEST_SIZE_B      15U   /* B allocates 15 B */
#define MEM_TEST_SIZE_C      20U   /* C allocates 20 B */
#define MEM_TEST_SIZE_D       5U   /* D allocates  5 B */

/* ── Thread resources ────────────────────────────────────────────────────────
 * Stack: 2048 B — 4 nested frames + volatile locals + Zephyr overhead.
 * Priority: 7 — same as net_tx/net_rx, no scheduling interference.
 */
K_THREAD_STACK_DEFINE(mem_test_stack, 2048);
static struct k_thread mem_test_tcb;
static k_tid_t         mem_test_tid;
static volatile bool   mem_test_running;

/* ── Scenario helper ─────────────────────────────────────────────────────────
 *
 * Returns true when D should free A's p1 on this iteration.
 * Change MEM_TEST_SCENARIO to switch between edge cases without touching
 * any other code.
 */
static inline bool _mt_should_free_p1(uint32_t iter)
{
#if   MEM_TEST_SCENARIO == 1
	/* All iterations: D frees p1 — clean cross-chain baseline. */
	ARG_UNUSED(iter);
	return true;

#elif MEM_TEST_SCENARIO == 2
	/* No iteration frees p1 — pure leak, no cross-chain. */
	ARG_UNUSED(iter);
	return false;

#elif MEM_TEST_SCENARIO == 3
	/* Iteration 2 leaks — mixed: one leak + two cross-chain frees. */
	return (iter != 2U);

#elif MEM_TEST_SCENARIO == 4
	/* Only iteration 1 frees p1 — two leaks + one cross-chain free. */
	return (iter == 1U);

#else
#error "MEM_TEST_SCENARIO must be 1, 2, 3, or 4"
#endif
}

/* ── D (mt_func_d) ───────────────────────────────────────────────────────────
 *
 * Allocates p4 (5 B), frees its OWN p4, then frees A's p1 (cross-chain ★).
 * The cross-chain free is conditional on the scenario selector.
 */
static __noinline void mt_func_d(uint32_t iter, uint8_t *p1)
{
	uint8_t * volatile p4 = (uint8_t *)k_malloc(MEM_TEST_SIZE_D);

	if (p4 != NULL) {
		memset(p4, 0xD4U, MEM_TEST_SIZE_D);
		k_free(p4);   /* D frees its own */
	}

	/* Cross-chain free ★: D releases A's block on A's behalf.
	 * Whether this fires depends on the scenario selector.
	 */
	if (_mt_should_free_p1(iter) && p1 != NULL) {
		k_free(p1);
	}
}

/* ── C (mt_func_c) ───────────────────────────────────────────────────────────
 *
 * Allocates p3 (20 B), calls D while holding p3, frees own p3 on unwind.
 */
static __noinline void mt_func_c(uint32_t iter, uint8_t *p1)
{
	uint8_t * volatile p3 = (uint8_t *)k_malloc(MEM_TEST_SIZE_C);

	if (p3 != NULL) {
		memset(p3, 0xC3U, MEM_TEST_SIZE_C);
		mt_func_d(iter, p1);   /* nested call while holding p3 */
		k_free(p3);             /* C frees its own */
	}
}

/* ── B (mt_func_b) ───────────────────────────────────────────────────────────
 *
 * Allocates p2 (15 B), calls C while holding p2, frees own p2 on unwind.
 */
static __noinline void mt_func_b(uint32_t iter, uint8_t *p1)
{
	uint8_t * volatile p2 = (uint8_t *)k_malloc(MEM_TEST_SIZE_B);

	if (p2 != NULL) {
		memset(p2, 0xB2U, MEM_TEST_SIZE_B);
		mt_func_c(iter, p1);   /* nested call while holding p2 */
		k_free(p2);             /* B frees its own */
	}
}

/* ── A (mt_func_a) ───────────────────────────────────────────────────────────
 *
 * Allocates p1 (10 B), passes ownership down to B→C→D.
 * Does NOT free p1 — D is responsible for releasing it (cross-chain ★).
 *
 * In Scenario 2 (MEM_TEST_SCENARIO=2) D never frees p1, so p1 leaks.
 * The leak is attributable to this exact call path and appears in the
 * Heap Profiler Leak Report under mt_func_a.
 */
static __noinline void mt_func_a(uint32_t iter)
{
	uint8_t * volatile p1 = (uint8_t *)k_malloc(MEM_TEST_SIZE_A);

	if (p1 != NULL) {
		memset(p1, 0xA1U, MEM_TEST_SIZE_A);
		mt_func_b(iter, p1);   /* ownership travels down to D */
	}
	/* NO k_free here — D owns the release decision.
	 * If D skips the free (scenario 2/3/4), p1 leaks. */
}

/* ── Thread entry ────────────────────────────────────────────────────────────
 *
 * Runs the A/B/C/D chain in periodic batches of MEM_TEST_ITERATIONS.
 *
 * Timeline per batch:
 *   [warmup or batch-gap sleep]
 *   iter 1: mt_func_a → 4 k_malloc/k_free → k_sleep(200 ms)
 *   iter 2: mt_func_a → 4 k_malloc/k_free → k_sleep(200 ms)
 *   iter 3: mt_func_a → 4 k_malloc/k_free → k_sleep(200 ms)
 *   [MEM_TEST_BATCH_GAP_MS quiet gap]
 *   [repeat]
 *
 * With MEM_TEST_BATCH_GAP_MS=8000 and a 46 s capture, ~5 batches are
 * guaranteed to be captured regardless of when the capture starts.
 *
 * The ledger numbers within a single batch are small and hand-verifiable
 * (Scenario 1: A alloc=30 freed=30 outstanding=0, D released=45 B).
 * Use the UI time-range filter to isolate a single batch if needed.
 */
static void mem_test_fn(void *p1, void *p2, void *p3)
{
	ARG_UNUSED(p1); ARG_UNUSED(p2); ARG_UNUSED(p3);

	/* Wait for probe + UART to be fully up (see MEM_TEST_WARMUP_MS comment) */
	k_sleep(K_MSEC(MEM_TEST_WARMUP_MS));

	while (mem_test_running) {
		/* ── One batch of MEM_TEST_ITERATIONS allocations ─────────── */
		for (uint32_t iter = 1U; iter <= MEM_TEST_ITERATIONS; iter++) {
			mt_func_a(iter);
			k_sleep(K_MSEC(200));   /* clean separation between iterations */
		}

		/* ── Quiet gap before next batch ──────────────────────────── */
		if (MEM_TEST_BATCH_GAP_MS > 0U) {
			k_sleep(K_MSEC(MEM_TEST_BATCH_GAP_MS));
		}
	}
}

/* ── Module init ─────────────────────────────────────────────────────────────
 *
 * SYS_INIT priority 56 — after all other dummy modules (50–55).
 */
static int dummy_mem_test_init(void)
{
	mem_test_running = true;

	mem_test_tid = k_thread_create(
		&mem_test_tcb,
		mem_test_stack,
		K_THREAD_STACK_SIZEOF(mem_test_stack),
		mem_test_fn,
		NULL, NULL, NULL,
		7,   /* priority — same as net_tx/net_rx */
		0,
		K_NO_WAIT);
	k_thread_name_set(mem_test_tid, "mem_test");

	return 0;
}

SYS_INIT(dummy_mem_test_init, APPLICATION, 56);