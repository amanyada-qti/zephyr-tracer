/*
 * SPDX-License-Identifier: Apache-2.0
 *
 * @file dummy_sync.c
 * @brief Dummy Synchronization Module — exercises semaphores, mutexes, timers.
 *
 * Purpose
 * ───────
 * Generates the following CTF trace events so that the Thread State Timeline
 * can display SLEEPING, PENDING, and RUNNING states:
 *
 *   semaphore_take_enter      — sync_waiter enters k_sem_take
 *   semaphore_take_blocking   — semaphore unavailable, thread blocks
 *   semaphore_take_exit       — semaphore acquired after wake-up
 *   semaphore_give_enter/exit — timer callback gives the semaphore
 *   mutex_lock_enter          — mutex_high enters k_mutex_lock
 *   mutex_lock_blocking       — mutex held by mutex_low, high-prio blocks
 *   mutex_lock_exit           — mutex acquired after low-prio releases
 *   mutex_unlock_enter/exit   — both threads unlock
 *   timer_status_sync_*       — (if CONFIG_TRACING_TIMER=y)
 *
 * Thread design
 * ─────────────
 *
 *  sync_waiter  [prio=7]
 *    Calls k_sem_take(&test_sem, K_FOREVER) in a loop.
 *    Blocks until the 200 ms periodic timer fires and gives the semaphore.
 *    Generates: semaphore_take_blocking → semaphore_take_exit
 *
 *  mutex_low    [prio=7]
 *    Acquires test_mutex, sleeps 50 ms (holding it), then releases.
 *    Generates: mutex_lock_enter → mutex_lock_exit → mutex_unlock_*
 *
 *  mutex_high   [prio=5]
 *    Tries to acquire test_mutex every 30 ms.
 *    Because mutex_low holds it for 50 ms, mutex_high blocks.
 *    Generates: mutex_lock_blocking → mutex_lock_exit
 *
 * Requires (prj.conf)
 * ───────────────────
 *   CONFIG_TRACING_SEMAPHORE=y
 *   CONFIG_TRACING_MUTEX=y
 *   CONFIG_TRACING_TIMER=y   (optional — adds timer events)
 *   CONFIG_DUMMY_SYNC_ENABLED=y
 *
 * Auto-starts via SYS_INIT(APPLICATION, 55).
 * No dependency on ztracer_probe or zephyr_app_profiler.
 */

#include "dummy_sync.h"
#include <zephyr/kernel.h>
#include <zephyr/init.h>

/* ── Synchronisation objects ─────────────────────────────────────────────── */

/* Semaphore: initialised to 0 (unavailable).
 * sync_waiter blocks on it; the periodic timer gives it every 200 ms.
 */
K_SEM_DEFINE(test_sem, 0, 1);

/* Mutex: shared between mutex_low (prio=7) and mutex_high (prio=5).
 * mutex_low holds it for 50 ms, causing mutex_high to block.
 */
K_MUTEX_DEFINE(test_mutex);

/* Periodic timer: fires every 200 ms and gives test_sem. */
static struct k_timer test_timer;

/* ── Thread stacks ───────────────────────────────────────────────────────── */

#define SYNC_STACK_SIZE 1024

K_THREAD_STACK_DEFINE(sync_waiter_stack,   SYNC_STACK_SIZE);
K_THREAD_STACK_DEFINE(mutex_low_stack,     SYNC_STACK_SIZE);
K_THREAD_STACK_DEFINE(mutex_high_stack,    SYNC_STACK_SIZE);

static struct k_thread sync_waiter_tcb;
static struct k_thread mutex_low_tcb;
static struct k_thread mutex_high_tcb;

static k_tid_t sync_waiter_tid;
static k_tid_t mutex_low_tid;
static k_tid_t mutex_high_tid;

static volatile bool sync_running;

/* ── Timer expiry callback ───────────────────────────────────────────────── */

static void timer_expiry_fn(struct k_timer *timer)
{
	/* Give the semaphore from the timer ISR context.
	 * This wakes sync_waiter, generating:
	 *   semaphore_give_enter → semaphore_give_exit
	 */
	k_sem_give(&test_sem);
}

/* ── Thread functions ────────────────────────────────────────────────────── */

static void sync_waiter_fn(void *p1, void *p2, void *p3)
{
	ARG_UNUSED(p1); ARG_UNUSED(p2); ARG_UNUSED(p3);

	while (sync_running) {
		/* Blocks here until the timer fires.
		 * Generates:
		 *   semaphore_take_enter
		 *   semaphore_take_blocking  ← PENDING state in visualizer
		 *   semaphore_take_exit      ← RUNNING state resumes
		 */
		k_sem_take(&test_sem, K_FOREVER);

		/* Brief busy period after waking — visible as RUNNING */
		k_busy_wait(200U);
	}
}

static void mutex_low_fn(void *p1, void *p2, void *p3)
{
	ARG_UNUSED(p1); ARG_UNUSED(p2); ARG_UNUSED(p3);

	/* Stagger start so mutex_high is already waiting when we first lock */
	k_sleep(K_MSEC(5));

	while (sync_running) {
		/* Acquire mutex — generates mutex_lock_enter + mutex_lock_exit */
		k_mutex_lock(&test_mutex, K_FOREVER);

		/* Hold the mutex for 50 ms while sleeping.
		 * During this window, mutex_high (prio=5) will try to lock and
		 * block, generating mutex_lock_blocking.
		 */
		k_sleep(K_MSEC(50));

		/* Release — generates mutex_unlock_enter + mutex_unlock_exit */
		k_mutex_unlock(&test_mutex);

		/* Gap before next acquisition */
		k_sleep(K_MSEC(30));
	}
}

static void mutex_high_fn(void *p1, void *p2, void *p3)
{
	ARG_UNUSED(p1); ARG_UNUSED(p2); ARG_UNUSED(p3);

	/* Stagger start so mutex_low acquires first */
	k_sleep(K_MSEC(10));

	while (sync_running) {
		/* Try to acquire mutex.
		 * mutex_low holds it for 50 ms, so this blocks, generating:
		 *   mutex_lock_enter
		 *   mutex_lock_blocking  ← PENDING state in visualizer
		 *   mutex_lock_exit      ← RUNNING state resumes
		 */
		k_mutex_lock(&test_mutex, K_FOREVER);

		/* Brief work while holding the mutex */
		k_busy_wait(500U);

		/* Release */
		k_mutex_unlock(&test_mutex);

		/* Wait before next contention cycle */
		k_sleep(K_MSEC(20));
	}
}

/* ── SYS_INIT ────────────────────────────────────────────────────────────── */

static int dummy_sync_init(void)
{
	sync_running = true;

	/* Start the 200 ms periodic timer that gives test_sem */
	k_timer_init(&test_timer, timer_expiry_fn, NULL);
	k_timer_start(&test_timer, K_MSEC(200), K_MSEC(200));

	/* Spawn sync_waiter — blocks on semaphore */
	sync_waiter_tid = k_thread_create(
		&sync_waiter_tcb, sync_waiter_stack,
		K_THREAD_STACK_SIZEOF(sync_waiter_stack),
		sync_waiter_fn, NULL, NULL, NULL,
		7, 0, K_NO_WAIT);
	k_thread_name_set(sync_waiter_tid, "sync_waiter");

	/* Spawn mutex_low — holds mutex for 50 ms */
	mutex_low_tid = k_thread_create(
		&mutex_low_tcb, mutex_low_stack,
		K_THREAD_STACK_SIZEOF(mutex_low_stack),
		mutex_low_fn, NULL, NULL, NULL,
		7, 0, K_NO_WAIT);
	k_thread_name_set(mutex_low_tid, "mutex_low");

	/* Spawn mutex_high — contends for mutex, blocks on it */
	mutex_high_tid = k_thread_create(
		&mutex_high_tcb, mutex_high_stack,
		K_THREAD_STACK_SIZEOF(mutex_high_stack),
		mutex_high_fn, NULL, NULL, NULL,
		5, 0, K_NO_WAIT);
	k_thread_name_set(mutex_high_tid, "mutex_high");

	return 0;
}

SYS_INIT(dummy_sync_init, APPLICATION, 55);