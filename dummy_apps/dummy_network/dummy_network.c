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
 * net_tx [stack=768B, prio=7]:
 *   5ms CPU burn / 150ms period -> ~3% CPU load
 *   512B heap TX buffer, held 30ms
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
K_THREAD_STACK_DEFINE(net_tx_stack, 768);

static struct k_thread net_rx_tcb;
static struct k_thread net_tx_tcb;
static k_tid_t         net_rx_tid;
static k_tid_t         net_tx_tid;
static volatile bool   net_running;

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
		k_sleep(K_MSEC(50));
		for (i = 0U; i < allocated; i++) {
			if (pkts[i] != NULL) {
				k_mem_slab_free(&net_slab, pkts[i]);
				pkts[i] = NULL;
			}
		}
		k_sleep(K_MSEC(140));
	}
}

/* net_tx_alloc_buffer and net_tx_build_packet create a multi-level call chain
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

static void net_tx_fn(void *p1, void *p2, void *p3)
{
	ARG_UNUSED(p1); ARG_UNUSED(p2); ARG_UNUSED(p3);
	k_sleep(K_MSEC(20));
	while (net_running) {
		k_busy_wait(5000U);
		uint8_t *tx_buf = net_tx_build_packet();
		if (tx_buf != NULL) {
			k_sleep(K_MSEC(30));
			k_free(tx_buf);
		} else {
			k_sleep(K_MSEC(30));
		}
		k_sleep(K_MSEC(115));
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
