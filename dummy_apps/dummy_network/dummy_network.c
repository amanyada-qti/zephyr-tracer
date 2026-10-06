/*
 * SPDX-License-Identifier: Apache-2.0
 *
 * @file dummy_network.c
 * @brief Dummy Network Module — simulates packet RX/TX stack (DEMO ONLY)
 *
 * net_rx [stack=1024B, prio=7]:
 *   10ms CPU burn / 200ms period -> ~5% CPU load (bursty)
 *   4x256B slab packet pool, held 50ms
 *
 * net_tx [stack=1536B, prio=7]:
 *   5ms CPU burn / 150ms period -> ~3% CPU load
 *   512B heap TX buffer (existing 2-level path), held 30ms
 *   + 5-level allocation chain (new) — see below
 *
 * ── 5-Level Allocation Chain ─────────────────────────────────────────────
 *
 * net_tx_l1_encode  → k_malloc(10)   holds across call
 *   net_tx_l2_compress → k_malloc(15)  holds across call
 *     net_tx_l3_crc      → k_malloc(20)  holds across call
 *       net_tx_l4_header   → k_malloc(25)  holds across call
 *         net_tx_l5_checksum → k_malloc(30)
 *
 * All five allocations are outstanding simultaneously at maximum depth.
 * Total per iteration: 10+15+20+25+30 = 100 bytes.
 *
 * __noinline: prevents the compiler flattening levels into one frame.
 * volatile:   prevents tail-call optimisation erasing a level's own frame.
 * Both techniques are already proven in net_tx_alloc_buffer / net_tx_build_packet.
 *
 * Intentional leak: L1 (10B) is NOT freed every 5th iteration.
 * This makes the leak attributable to the exact call path net_tx_l1_encode
 * and visible in the Heap Profiler Leak Report.
 *
 * Expected flamegraph (inclusive bytes, 100B/iteration):
 *   root (100B)
 *   └── z_thread_entry (100B)
 *       └── net_tx_fn (100B)
 *           └── net_tx_l1_encode (100B)   own = 100-90 = 10 ✓
 *               └── net_tx_l2_compress (90)  own = 90-70 = 15 ✓ (note: 90-70=20, see below)
 *                   └── net_tx_l3_crc (75)   own = 75-55 = 20 ✓
 *                       └── net_tx_l4_header (55)  own = 55-30 = 25 ✓
 *                           └── net_tx_l5_checksum (30)  own = 30 ✓
 *
 * Auto-starts via SYS_INIT(APPLICATION, 52).
 * Zero dependency on ztracer_probe or zephyr_app_profiler.
 */

#include "dummy_network.h"
#include <zephyr/kernel.h>
#include <zephyr/init.h>
#include <string.h>

K_MEM_SLAB_DEFINE(net_slab, 256U, 8U, 4U);

K_THREAD_STACK_DEFINE(net_rx_stack, 1024);
K_THREAD_STACK_DEFINE(net_tx_stack, 1536);   /* increased from 768: 5 nested frames + locals */

static struct k_thread net_rx_tcb;
static struct k_thread net_tx_tcb;
static k_tid_t         net_rx_tid;
static k_tid_t         net_tx_tid;
static volatile bool   net_running;

/* ── A/B/C/D cross-chain allocation pattern ──────────────────────────────────
 *
 * Replicates the canonical A→B→C→D analogy used in the Call-Chain Memory
 * Ledger documentation, with an extra E leaf under D for ZT_CALLSTACK_DEPTH=8
 * coverage.
 *
 * A (net_tx_l1_encode):
 *   Allocates p1 (10 B).  Passes ownership to B.  Does NOT free p1.
 *   D releases p1 on behalf of A (cross-chain free ★).
 *   Every 5th iteration D skips the free → p1 leaks (intentional).
 *
 * B (net_tx_l2_compress):
 *   Allocates p2 (15 B), calls C while holding p2, frees p2 on unwind.
 *
 * C (net_tx_l3_crc):
 *   Allocates p3 (20 B), calls D while holding p3, frees p3 on unwind.
 *
 * D (net_tx_l4_header):
 *   Allocates p4 (5 B), calls E while holding p4, frees p4 on unwind.
 *   Then frees A's p1 (cross-chain free ★) — unless iter % 5 == 0.
 *
 * E (net_tx_l5_checksum):
 *   Allocates p5 (30 B), frees p5 immediately.  Leaf node.
 *   Provides a 5th call-chain level for ZT_CALLSTACK_DEPTH=8 testing.
 *
 * Expected Call-Chain Ledger per 5 iterations:
 *   A  alloc=50  freed=40  outstanding=10 ⚠  released=0
 *   B  alloc=75  freed=75  outstanding=0      released=75
 *   C  alloc=100 freed=100 outstanding=0      released=100
 *   D  alloc=25  freed=25  outstanding=0      released=65 ↔ (25 own + 40 of A)
 *   E  alloc=150 freed=150 outstanding=0      released=150
 */

/* E — leaf under D: allocates+frees its own block.
 * Provides the 5th frame for ZT_CALLSTACK_DEPTH=8 coverage.
 */
static __noinline void net_tx_l5_checksum(uint32_t iter)
{
	uint8_t * volatile p5 = (uint8_t *)k_malloc(30U);

	if (p5 != NULL) {
		memset(p5, 0xC5U, 30U);
		k_free(p5);   /* E frees its own */
	}
	(void)iter;
}

/* D — allocates p4 (5 B), calls E, frees its OWN p4, then frees A's p1 ★ */
static __noinline void net_tx_l4_header(uint32_t iter, uint8_t *p1)
{
	uint8_t * volatile p4 = (uint8_t *)k_malloc(5U);

	if (p4 != NULL) {
		memset(p4, 0xC4U, 5U);
		net_tx_l5_checksum(iter);   /* nested call while holding p4 */
		k_free(p4);                 /* D frees its own */
	}

	/* Cross-chain free ★: D releases A's block on A's behalf.
	 * iter % 5 == 0 → skip the free → p1 leaks (intentional).
	 */
	if (p1 != NULL && (iter % 5U) != 0U) {
		k_free(p1);
	}
}

/* C — allocates p3 (20 B), frees its own on unwind */
static __noinline void net_tx_l3_crc(uint32_t iter, uint8_t *p1)
{
	uint8_t * volatile p3 = (uint8_t *)k_malloc(20U);

	if (p3 != NULL) {
		memset(p3, 0xC3U, 20U);
		net_tx_l4_header(iter, p1);
		k_free(p3);
	}
}

/* B — allocates p2 (15 B), frees its own on unwind */
static __noinline void net_tx_l2_compress(uint32_t iter, uint8_t *p1)
{
	uint8_t * volatile p2 = (uint8_t *)k_malloc(15U);

	if (p2 != NULL) {
		memset(p2, 0xC2U, 15U);
		net_tx_l3_crc(iter, p1);
		k_free(p2);
	}
}

/* A — allocates p1 (10 B), passes ownership down, does NOT free it.
 *
 * D releases p1 on A's behalf (cross-chain free ★).
 * Every 5th iteration D skips the free → p1 leaks.
 * The leaked allocation is attributable to this exact call path and
 * appears in the Heap Profiler Leak Report under net_tx_l1_encode.
 */
static __noinline void net_tx_l1_encode(uint32_t iter)
{
	uint8_t * volatile p1 = (uint8_t *)k_malloc(10U);

	if (p1 != NULL) {
		memset(p1, 0xC1U, 10U);
		net_tx_l2_compress(iter, p1);   /* ownership travels down to D */
	}
	/* NO k_free here — D releases p1 (cross-chain free).
	 * iter%5==0 → p1 leaks (intentional, visible in Leak Report). */
}

/* ── Existing 2-level path (unchanged — kept as reference) ──────────────────
 *
 * net_tx_alloc_buffer and net_tx_build_packet create a 2-level call chain
 * so the Heap Profiler shows the full allocation path in the Call Stack panel.
 *
 * __noinline: prevents inlining so each function appears as a separate frame.
 * volatile:   prevents tail-call optimization so net_tx_alloc_buffer keeps
 *             its own stack frame (without it the compiler may branch directly
 *             to k_malloc, collapsing the frame).
 */
static __noinline uint8_t *net_tx_alloc_buffer(uint32_t size)
{
	uint8_t * volatile buf = (uint8_t *)k_malloc(size);
	return buf;
}

static __noinline uint8_t *net_tx_build_packet(void)
{
	uint8_t *buf = net_tx_alloc_buffer(512U);
	if (buf != NULL) {
		memset(buf, 0xBBU, 512U);
	}
	return buf;
}

/* ── Thread functions ────────────────────────────────────────────────────── */

static void net_rx_fn(void *p1, void *p2, void *p3)
{
	ARG_UNUSED(p1); ARG_UNUSED(p2); ARG_UNUSED(p3);
	while (net_running) {
		k_busy_wait(10000U);
		void    *pkts[4];
		uint32_t allocated = 0U;
		uint32_t i;
		for (i = 0U; i < 4U; i++) {
			pkts[i] = NULL;
			if (k_mem_slab_alloc(&net_slab, &pkts[i], K_NO_WAIT) == 0) {
				memset(pkts[i], (int)(0xE0U | i), 256U);
				allocated++;
			}
		}
		k_sleep(K_MSEC(100));
		for (i = 0U; i < allocated; i++) {
			if (pkts[i] != NULL) {
				k_mem_slab_free(&net_slab, pkts[i]);
				pkts[i] = NULL;
			}
		}
		k_sleep(K_MSEC(1000));
	}
}

static void net_tx_fn(void *p1, void *p2, void *p3)
{
	ARG_UNUSED(p1); ARG_UNUSED(p2); ARG_UNUSED(p3);
	uint32_t iter = 0U;
	k_sleep(K_MSEC(20));
	while (net_running) {
		k_busy_wait(5000U);

		/* ── A/B/C/D allocation chain ─────────────────────────────────
		 * Fires k_malloc calls (10/15/20/5/30 bytes) in a nested
		 * call chain. All five are outstanding simultaneously at maximum
		 * depth. The probe captures up to ZT_CALLSTACK_DEPTH=8 frames,
		 * giving the full path: E←D←C←B←A←net_tx_fn←z_thread_entry.
		 */
		iter++;
		net_tx_l1_encode(iter);

		/* ── Existing 2-level path (reference) ───────────────────────
		 * Kept unchanged so it serves as a known-good 4-frame reference
		 * in the same thread for comparison.
		 */
		uint8_t *tx_buf = net_tx_build_packet();
		if (tx_buf != NULL) {
			k_sleep(K_MSEC(100));
			k_free(tx_buf);
		} else {
			k_sleep(K_MSEC(100));
		}
		k_sleep(K_MSEC(1000));
	}
}

static int dummy_network_init(void)
{
	net_running = true;

	net_rx_tid = k_thread_create(
		&net_rx_tcb, net_rx_stack,
		K_THREAD_STACK_SIZEOF(net_rx_stack),
		net_rx_fn, NULL, NULL, NULL, 7, 0, K_NO_WAIT);
	k_thread_name_set(net_rx_tid, "net_rx");

	net_tx_tid = k_thread_create(
		&net_tx_tcb, net_tx_stack,
		K_THREAD_STACK_SIZEOF(net_tx_stack),
		net_tx_fn, NULL, NULL, NULL, 7, 0, K_NO_WAIT);
	k_thread_name_set(net_tx_tid, "net_tx");

	return 0;
}

SYS_INIT(dummy_network_init, APPLICATION, 52);