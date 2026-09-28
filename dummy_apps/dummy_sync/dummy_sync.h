/*
 * SPDX-License-Identifier: Apache-2.0
 *
 * @file dummy_sync.h
 * @brief Public header for the dummy synchronization module.
 *
 * This module exercises Zephyr semaphores, mutexes, and timers to generate
 * semaphore_take_blocking, mutex_lock_blocking, and timer_status_sync_blocking
 * events in the CTF trace.
 *
 * Requires:
 *   CONFIG_TRACING_SEMAPHORE=y
 *   CONFIG_TRACING_MUTEX=y
 *   CONFIG_TRACING_TIMER=y
 *
 * Auto-starts via SYS_INIT(APPLICATION, 55).
 */

#ifndef DUMMY_SYNC_H
#define DUMMY_SYNC_H

#endif /* DUMMY_SYNC_H */