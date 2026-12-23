// Copyright (c) 2024 Qualcomm Innovation Center, Inc. All rights reserved.
// SPDX-License-Identifier: BSD-3-Clause-Clear

/**
 * @file ztracer_shell_dump.c
 * @brief zTracer shell commands for the RAM tracing backend.
 *
 * Commands:
 *   trace_start [<seconds>] — enable tracing; auto-stops after <seconds> or
 *                             when the buffer is full
 *   trace_stop              — disable tracing
 *   trace_status            — show buffer fill level
 *   dump_traces             — hexdump the CTF buffer to the console
 *   trace_save [<path>]     — save the CTF buffer to the filesystem
 *                             (default: CONFIG_ZTRACER_SAVE_PATH)
 *   cpu_load [<window_ms>]  — print current per-CPU load
 *   cpu_stress [start [<ramp_s> [<hold_s>]]] | stop | status
 *                            — synthetic trapezoidal CPU load generator
 *
 * Only compiled when CONFIG_ZTRACER_SHELL=y (= SHELL && TRACING_BACKEND_RAM).
 */

#define DISABLE_SYSCALL_TRACING

#include <zephyr/shell/shell.h>
#include <zephyr/kernel.h>
#include <zephyr/init.h>
#include <stdlib.h>
#include <string.h>
#include <ctype.h>
#include <tracing_core.h>
#include <tracing_backend.h>
#include "ztracer_probe_mod.h"
#if defined(CONFIG_FILE_SYSTEM)
#include <zephyr/fs/fs.h>
#include "ztracer_metadata.h"
#endif

/* ── RAM buffer (defined in tracing_backend_ram.c) ──────────────────────── */
extern uint8_t ram_tracing[CONFIG_RAM_TRACING_BUFFER_SIZE];

/* ── Module state ────────────────────────────────────────────────────────── */
static struct k_timer  trace_auto_stop_timer;
static bool            trace_started_once;   /* true after first trace_start */
static uint32_t        trace_start_offset;   /* fill level at trace_start    */

/* ── "time taken" tracking (elapsed capture duration) ────────────────────────
 * trace_start_time_ms is latched to k_uptime_get() whenever tracing starts
 * (trace_start, or boot-time capture via CONFIG_ZTRACER_BOOT_TIME_ENABLE).
 * trace_stop_time_ms is latched whenever tracing stops, from any of the
 * three stop paths:
 *   1. trace_stop shell command (cmd_trace_stop)
 *   2. optional trace_start <seconds> auto-stop timer (trace_auto_stop_cb)
 *   3. RAM buffer becoming full (ztracer_probe_mod.c calls
 *      ztracer_notify_trace_stopped() -- see ztracer_notify_trace_stopped()
 *      below)
 * trace_status reads these to compute and print "time taken" in seconds.
 * While tracing is still running, trace_status instead computes a live
 * elapsed time against k_uptime_get() so repeated calls show a running
 * clock.
 */
static int64_t trace_start_time_ms;
static int64_t trace_stop_time_ms;
static bool    trace_stop_time_latched;  /* true once trace_stop_time_ms is valid */

void ztracer_notify_trace_stopped(void)
{
	if (!trace_stop_time_latched) {
		trace_stop_time_latched = true;
		trace_stop_time_ms = k_uptime_get();
	}
}

/** @brief Number of bytes written to ram_tracing[] since it was last
 *  reset and sentinel-filled. See ztracer_ram_fill_level(). */
static uint32_t trace_fill_level(void)
{
	return ztracer_ram_fill_level(ram_tracing, CONFIG_RAM_TRACING_BUFFER_SIZE);
}

/*
 * The RAM backend stops writing when (pos + length) > buffer size, so the
 * last few bytes may remain zero if the final event didn't reach the end.
 * We consider the buffer "full" when 99% or more is used, which is a reliable
 * proxy for the backend's internal buffer_full flag (which is not accessible).
 */
static bool trace_buffer_full(void)
{
	uint32_t used = trace_fill_level();
	/* Buffer is full when less than 1% (or 512 bytes, whichever is smaller) remains */
	uint32_t threshold = CONFIG_RAM_TRACING_BUFFER_SIZE -
		MIN(CONFIG_RAM_TRACING_BUFFER_SIZE / 100, 512U);
	return used >= threshold;
}

/* ── Auto-stop timer callback ────────────────────────────────────────────── */
static void trace_auto_stop_cb(struct k_timer *timer)
{
	ARG_UNUSED(timer);
	if (is_tracing_enabled()) {
		tracing_cmd_handle("disable", 7);
		printk("zTracer: auto-stop timer expired, tracing disabled\n");
		ztracer_notify_trace_stopped();
	}
}

/* ── Shell module init: set up the auto-stop timer ───────────────────────── */
/*
 * The boot gate (disabling tracing at APPLICATION/1) has moved to
 * ztracer_probe_mod.c so it also works when the shell is disabled.
 * This init sets up the auto-stop timer and, when boot-time capture is
 * enabled, marks the trace as already started so that trace_status and
 * dump_traces report the correct state.
 */
int ztracer_shell_init(void)
{
	k_timer_init(&trace_auto_stop_timer, trace_auto_stop_cb, NULL);

#if defined(CONFIG_ZTRACER_BOOT_TIME_ENABLE)
	/* Boot-time capture: tracing is already running from APPLICATION/0.
	 * Mark the session as started so trace_status shows "started = yes"
	 * and dump_traces dumps from offset 0 (the beginning of the buffer). */
	trace_started_once  = true;
	trace_start_offset  = 0U;
	trace_start_time_ms = k_uptime_get();
#endif

	return 0;
}
SYS_INIT(ztracer_shell_init, APPLICATION, 2);

/* ── trace_start ─────────────────────────────────────────────────────────── */
static int cmd_trace_start(const struct shell *sh, size_t argc, char **argv)
{
	if (is_tracing_enabled()) {
		shell_warn(sh, "trace_start: tracing is already enabled");
		return 0;
	}

	if (trace_buffer_full()) {
		shell_error(sh, "trace_start: RAM buffer is full — reboot to clear it");
		return -ENOMEM;
	}

	/* Reset the RAM backend's write position to 0 and sentinel-fill the
	 * buffer so the next byte written always lands on byte 0 of a real
	 * CTF event boundary. This keeps trace_start_offset exact and lets
	 * trace_fill_level() measure "used" precisely even if the final
	 * event ends in zero bytes. Safe to call repeatedly without a
	 * reboot. */
	ztracer_ram_reset_and_sentinel_fill(ram_tracing, CONFIG_RAM_TRACING_BUFFER_SIZE);

	trace_start_offset = 0U;
	trace_started_once = true;
	trace_start_time_ms = k_uptime_get();
	trace_stop_time_ms = 0;
	trace_stop_time_latched = false;

	tracing_cmd_handle("enable", 6);

	if (argc >= 2) {
		uint32_t secs = (uint32_t)strtoul(argv[1], NULL, 10);
		if (secs == 0) {
			shell_error(sh, "trace_start: <seconds> must be > 0");
			tracing_cmd_handle("disable", 7);
			return -EINVAL;
		}
		k_timer_start(&trace_auto_stop_timer, K_SECONDS(secs), K_NO_WAIT);
		shell_print(sh,
			"trace_start: tracing enabled for up to %u s "
			"(or until buffer is full)", secs);
	} else {
		shell_print(sh,
			"trace_start: tracing enabled — will stop when buffer is full");
	}

	return 0;
}

/* ── trace_stop ──────────────────────────────────────────────────────────── */
static int cmd_trace_stop(const struct shell *sh, size_t argc, char **argv)
{
	ARG_UNUSED(argc);
	ARG_UNUSED(argv);

	k_timer_stop(&trace_auto_stop_timer);

	if (!is_tracing_enabled()) {
		shell_print(sh, "trace_stop: tracing was already disabled");
		return 0;
	}

	tracing_cmd_handle("disable", 7);
	shell_print(sh, "trace_stop: tracing disabled");
	ztracer_notify_trace_stopped();
	return 0;
}

/* ── trace_status ────────────────────────────────────────────────────────── */
static int cmd_trace_status(const struct shell *sh, size_t argc, char **argv)
{
	ARG_UNUSED(argc);
	ARG_UNUSED(argv);

	uint32_t used  = trace_fill_level();
	uint32_t total = CONFIG_RAM_TRACING_BUFFER_SIZE;
	uint32_t free_bytes = (used < total) ? (total - used) : 0;
	uint32_t pct   = (total > 0) ? (used * 100u / total) : 0;
	bool     timer_active = (k_timer_remaining_get(&trace_auto_stop_timer) > 0);

	/* "time taken" — elapsed capture duration in seconds.
	 *
	 * If tracing never started this boot: not applicable (0 s).
	 * If tracing is still running: live elapsed time against now, so
	 *   repeated trace_status calls show a running clock.
	 * If tracing has stopped (trace_stop, auto-stop timer, or the RAM
	 *   buffer filling up): the latched stop timestamp, so the value is
	 *   stable and reflects exactly how long the capture ran.
	 *   As a safety net, if tracing is disabled but the stop timestamp
	 *   was never latched (e.g. some future stop path forgets to call
	 *   ztracer_notify_trace_stopped()), latch it now so "time taken"
	 *   is still reported rather than silently wrong.
	 */
	int64_t elapsed_ms = 0;

	if (trace_started_once) {
		if (is_tracing_enabled()) {
			elapsed_ms = k_uptime_get() - trace_start_time_ms;
		} else {
			if (!trace_stop_time_latched) {
				ztracer_notify_trace_stopped();
			}
			elapsed_ms = trace_stop_time_ms - trace_start_time_ms;
		}
		if (elapsed_ms < 0) {
			elapsed_ms = 0;
		}
	}

	uint32_t elapsed_s_int  = (uint32_t)(elapsed_ms / 1000);
	uint32_t elapsed_ms_rem = (uint32_t)(elapsed_ms % 1000);

	shell_print(sh,
		"trace_status:\n"
		"  state       = %s\n"
		"  used        = %u / %u bytes (%u%%)\n"
		"  free        = %u bytes\n"
		"  buffer full = %s\n"
		"  auto-stop   = %s\n"
		"  started     = %s\n"
		"  time taken  = %u.%03u s",
		is_tracing_enabled() ? "ENABLED" : "DISABLED",
		used, total, pct,
		free_bytes,
		trace_buffer_full() ? "YES" : "no",
		timer_active ? "pending" : "not set",
		trace_started_once ? "yes (once this boot)" : "not yet",
		elapsed_s_int, elapsed_ms_rem);

	return 0;
}

/* ── Chunked hexdump with cooperative yields ─────────────────────────────────
 *
 * On 32-bit Balsam APSS, the Gunyah hypervisor watchdog has a bite time of
 * 15 s.  A plain shell_hexdump() of 512 KB takes 5+ minutes at 115200 baud
 * and keeps the shell thread running without yielding.  The watchdog feeder
 * thread never gets CPU time, so the watchdog bites and the board resets
 * silently.  The same crash is seen with any long shell output (e.g. fs read
 * of a large file).
 *
 * Fix: dump in chunks of DUMP_CHUNK_ROWS rows (4 KB of data = ~15 KB of
 * hexdump text), then call k_yield() to let the watchdog feeder and other
 * threads run.  At 115200 baud, 15 KB drains in ~1.3 s, well within the
 * 15 s watchdog bite time.
 */
#define DUMP_CHUNK_ROWS  256U   /* 256 rows × 16 bytes = 4 KB per chunk */

static void zt_hexdump_chunked(const struct shell *sh,
				const uint8_t *data, uint32_t len)
{
	uint32_t offset = 0U;

	while (offset < len) {
		uint32_t chunk_bytes = MIN(DUMP_CHUNK_ROWS * 16U, len - offset);

		shell_hexdump(sh, data + offset, chunk_bytes);
		offset += chunk_bytes;

		/* Yield between chunks so the watchdog feeder and other
		 * threads get CPU time. */
		if (offset < len) {
			k_yield();
		}
	}
}

/**
 * @brief cpu_load command helpers.
 *
 * Reports per-CPU load (%) over a short sampling window using the
 * free-running runtime-stats cycle counters, which never reset (unlike
 * cpu_load_metric_get(), used by the probe's monitor thread — calling
 * it here would corrupt the probe's own perf_cpu_load samples).
 *
 * Uses a true wall-clock cycle count (k_cycle_get_64()) as the load
 * denominator instead of execution_cycles_delta, because
 * k_thread_runtime_stats_cpu_get() only flushes the in-progress usage
 * window for the CPU the caller is currently running on; reading a
 * remote CPU's stats otherwise under-reports its idle time.
 *
 *   load% = active_delta * 100 / wall_delta
 */
#ifdef CONFIG_SMP
#define ZT_CPU_LOAD_NUM_CPUS CONFIG_MP_MAX_NUM_CPUS
#else
#define ZT_CPU_LOAD_NUM_CPUS 1
#endif

#define ZT_CPU_LOAD_DEFAULT_WINDOW_MS 100U

static int cmd_cpu_load(const struct shell *sh, size_t argc, char **argv)
{
	uint32_t window_ms = ZT_CPU_LOAD_DEFAULT_WINDOW_MS;

	if (argc >= 2) {
		window_ms = (uint32_t)strtoul(argv[1], NULL, 10);
		if (window_ms == 0U) {
			shell_error(sh, "cpu_load: <window_ms> must be > 0");
			return -EINVAL;
		}
	}

	struct k_thread_runtime_stats before[ZT_CPU_LOAD_NUM_CPUS];
	struct k_thread_runtime_stats after[ZT_CPU_LOAD_NUM_CPUS];
	bool have_before[ZT_CPU_LOAD_NUM_CPUS];

	for (int c = 0; c < ZT_CPU_LOAD_NUM_CPUS; c++) {
		have_before[c] = (k_thread_runtime_stats_cpu_get(c, &before[c]) == 0);
		if (!have_before[c]) {
			shell_warn(sh, "cpu_load: failed to read CPU%d stats", c);
		}
	}

	/* True wall-clock denominator — immune to which CPU is "current" and
	 * to any remote-CPU in-progress-usage-window flush timing (see the
	 * big comment above cmd_cpu_load()). */
	uint64_t wall_before = k_cycle_get_64();

	k_sleep(K_MSEC(window_ms));

	uint64_t wall_after = k_cycle_get_64();
	uint64_t delta_wall = wall_after - wall_before;

	shell_print(sh, "cpu_load: sampled over %u ms", window_ms);

	for (int c = 0; c < ZT_CPU_LOAD_NUM_CPUS; c++) {
		if (!have_before[c]) {
			continue;
		}

		if (k_thread_runtime_stats_cpu_get(c, &after[c]) != 0) {
			shell_warn(sh, "cpu_load: failed to re-read CPU%d stats", c);
			continue;
		}

		/* total_cycles = non-idle (ACTIVE) cycles only on this CPU
		 * (see the big comment above cmd_cpu_load() for why
		 * execution_cycles is NOT used as the denominator here). */
		uint64_t delta_active = after[c].total_cycles - before[c].total_cycles;

		uint32_t load_pct = 0U;

		if (delta_wall > 0U) {
			load_pct = (uint32_t)((delta_active * 100ULL) / delta_wall);
			if (load_pct > 100U) {
				load_pct = 100U;
			}
		}

		shell_print(sh, "  CPU%d load = %u%%", c, load_pct);
	}

	return 0;
}

/* ── dump_traces ─────────────────────────────────────────────────────────── */
/*
 * Dumps only the bytes written since trace_start (from trace_start_offset
 * to the current fill level).  If trace_start was never called, dumps
 * everything that is non-zero.
 */
static int cmd_dump_traces(const struct shell *sh, size_t argc, char **argv)
{
	ARG_UNUSED(argc);
	ARG_UNUSED(argv);

	if (is_tracing_enabled()) {
		shell_warn(sh,
			"dump_traces: tracing is still enabled — "
			"run trace_stop first for a clean capture");
	}

	uint32_t end    = trace_fill_level();
	uint32_t start  = trace_start_offset;

	if (end <= start) {
		shell_print(sh, "dump_traces: no new data since trace_start (0 bytes)");
		return 0;
	}

	uint32_t length = end - start;
	shell_print(sh,
		"Dumping CTF buffer: offset 0x%08x, length %u bytes...",
		start, length);
	zt_hexdump_chunked(sh, ram_tracing + start, length);

	return 0;
}

/* ── trace_save ──────────────────────────────────────────────────────────── */
/*
 * Saves the CTF window [trace_start_offset, fill_level) to a file on the
 * file system.  The file contains the raw CTF binary stream, which is
 * identical to tool/ctf/channel0_0.  trace_save also writes the matching
 * CTF TSDL metadata (embedded in the firmware image at build time; see
 * ztracer_metadata.h / gen_metadata_blob.py) into a file named "metadata"
 * in the same directory, so the retrieved pair can be copied straight
 * into ctf/ on the host (renaming the binary to channel0_0) with no
 * dependency on a checked-out Zephyr source tree.
 *
 * Usage:
 *   trace_save                       — saves to CONFIG_ZTRACER_SAVE_PATH
 *   trace_save /data:/ztrace/my.bin  — saves to the given path
 *
 * If the directory component of the path does not exist, it is created
 * automatically (one level deep — see zt_ensure_dir()).  The file is
 * overwritten if it already exists.
 *
 * Only compiled when CONFIG_FILE_SYSTEM=y.
 */
#if defined(CONFIG_FILE_SYSTEM)

#define ZT_METADATA_FILENAME "metadata"
#define ZT_PATH_MAX 128

/*
 * Builds <dir-of-trace_path>/metadata into out[].  trace_path's directory
 * component (up to and including the final '/') is preserved; the
 * filename itself is replaced with ZT_METADATA_FILENAME.  If trace_path
 * has no '/', the metadata file is written with no directory prefix.
 *
 * Returns 0 on success, -ENAMETOOLONG if out[] is too small.
 */
static int zt_build_metadata_path(const char *trace_path, char *out, size_t out_size)
{
	const char *last_slash = strrchr(trace_path, '/');
	size_t dir_len = (last_slash != NULL)
			 ? (size_t)(last_slash - trace_path) + 1U
			 : 0U;

	if (dir_len + sizeof(ZT_METADATA_FILENAME) > out_size) {
		return -ENAMETOOLONG;
	}

	if (dir_len > 0U) {
		memcpy(out, trace_path, dir_len);
	}
	memcpy(out + dir_len, ZT_METADATA_FILENAME, sizeof(ZT_METADATA_FILENAME));
	return 0;
}

/*
 * Ensures the directory component of `path` exists, creating it with
 * fs_mkdir() if necessary.  Only the immediate parent directory is
 * created (one level); this matches CONFIG_ZTRACER_SAVE_PATH's default
 * of "/data:/ztrace/ztrace.bin", where "/data:" is already a mounted
 * disk and only the "ztrace" directory under it may need creating.
 *
 * If `path` has no '/' (no directory component), this is a no-op.
 * -EEXIST from fs_mkdir() is treated as success.
 *
 * Returns 0 on success (including "already exists"), negative errno
 * otherwise.
 */
static int zt_ensure_dir(const char *path)
{
	const char *last_slash = strrchr(path, '/');

	if (last_slash == NULL) {
		return 0;
	}

	size_t dir_len = (size_t)(last_slash - path);
	char   dir[ZT_PATH_MAX];

	if (dir_len == 0U || dir_len >= sizeof(dir)) {
		return -ENAMETOOLONG;
	}

	memcpy(dir, path, dir_len);
	dir[dir_len] = '\0';

	int rc = fs_mkdir(dir);

	if (rc == -EEXIST) {
		rc = 0;
	}

	return rc;
}

/*
 * Writes the embedded CTF TSDL metadata blob to the given path.
 * Returns 0 on success, negative errno on failure.
 */
static int zt_write_metadata(const struct shell *sh, const char *path)
{
	struct fs_file_t f;

	fs_file_t_init(&f);

	int rc = fs_open(&f, path, FS_O_CREATE | FS_O_WRITE | FS_O_TRUNC);

	if (rc < 0) {
		shell_error(sh, "trace_save: metadata fs_open(%s) failed: %d", path, rc);
		return rc;
	}

	const char *data   = ztracer_metadata_data();
	uint32_t    size    = ztracer_metadata_size();
	uint32_t    written = 0U;

	while (written < size) {
		ssize_t w = fs_write(&f, data + written, size - written);

		if (w < 0) {
			shell_error(sh,
				"trace_save: metadata fs_write failed at offset %u: %d",
				written, (int)w);
			(void)fs_close(&f);
			return (int)w;
		}
		written += (uint32_t)w;
	}

	(void)fs_close(&f);

	shell_print(sh, "trace_save: saved metadata (%u bytes) to %s", written, path);
	return 0;
}

static int cmd_trace_save(const struct shell *sh, size_t argc, char **argv)
{
	if (is_tracing_enabled()) {
		shell_warn(sh,
			"trace_save: tracing is still enabled — "
			"run trace_stop first for a clean capture");
	}

	uint32_t end   = trace_fill_level();
	uint32_t start = trace_start_offset;

	if (end <= start) {
		shell_print(sh, "trace_save: no new data since trace_start (0 bytes)");
		return 0;
	}

	const char *path = (argc >= 2) ? argv[1] : CONFIG_ZTRACER_SAVE_PATH;
	uint32_t length  = end - start;

	int dir_rc = zt_ensure_dir(path);

	if (dir_rc < 0) {
		shell_error(sh, "trace_save: could not create directory for %s: %d",
			path, dir_rc);
		return dir_rc;
	}

	shell_print(sh, "trace_save: writing %u bytes to %s ...", length, path);

	struct fs_file_t f;

	fs_file_t_init(&f);

	int rc = fs_open(&f, path, FS_O_CREATE | FS_O_WRITE | FS_O_TRUNC);

	if (rc < 0) {
		shell_error(sh, "trace_save: fs_open(%s) failed: %d", path, rc);
		return rc;
	}

	/* Write in 4 KB chunks to avoid holding the shell thread for too long
	 * and to give other threads a chance to run between chunks. */
	const uint32_t CHUNK = 4096U;
	uint32_t written = 0U;
	int64_t  t0      = k_uptime_get();

	while (written < length) {
		uint32_t n = MIN(CHUNK, length - written);
		ssize_t  w = fs_write(&f, ram_tracing + start + written, n);

		if (w < 0) {
			shell_error(sh,
				"trace_save: fs_write failed at offset %u: %d",
				written, (int)w);
			(void)fs_close(&f);
			return (int)w;
		}
		written += (uint32_t)w;
	}

	(void)fs_close(&f);

	uint32_t elapsed_ms = (uint32_t)(k_uptime_get() - t0);

	shell_print(sh,
		"trace_save: saved %u bytes to %s in %u ms",
		written, path, elapsed_ms);

	/* Write the matching CTF metadata alongside ztrace.bin.  Non-fatal:
	 * if this fails, the trace data itself is already safely on disk,
	 * so report the error but still return success for the capture. */
	char metadata_path[ZT_PATH_MAX];
	int  meta_rc = zt_build_metadata_path(path, metadata_path, sizeof(metadata_path));

	if (meta_rc < 0) {
		shell_error(sh,
			"trace_save: path too long to derive metadata path (%d); "
			"skipping metadata write", meta_rc);
	} else {
		(void)zt_write_metadata(sh, metadata_path);
	}

	shell_print(sh,
		"  On the host: copy both files into ctf/ (rename the trace to "
		"channel0_0), then run: babeltrace2 ctf/");

	return 0;
}
#endif /* CONFIG_FILE_SYSTEM */

/**
 * @brief cpu_stress command: synthetic trapezoidal CPU load generator.
 *
 * Drives every CPU core 0% -> 100% (<ramp_s>) -> hold 100% (<hold_s>) ->
 * 0% (<ramp_s>). One low-priority worker thread per CPU implements a
 * software PWM: busy-waits for target_pct% of each 50 ms control slice
 * and sleeps the remainder, so k_thread_runtime_stats_cpu_get() reports
 * approximately target_pct% active time on that core.
 *
 * Usage:
 *   cpu_stress                                   — defaults (5s/5s/5s)
 *   cpu_stress start [<ramp_s> [<hold_s>]]
 *   cpu_stress stop                              — abort immediately
 *   cpu_stress status                            — print phase + per-CPU %
 */
#define ZT_STRESS_STACK_SIZE       1024U
#define ZT_STRESS_SLICE_US         50000U  /* 50 ms software-PWM control slice */
#define ZT_STRESS_DEFAULT_RAMP_S   5U
#define ZT_STRESS_DEFAULT_HOLD_S   5U
/* Lower priority (numerically higher) than the probe monitor thread and
 * the shell, so cpu_load / trace_* / watchdog feeding stay responsive
 * even while every core is pegged at 100%. */
#define ZT_STRESS_PRIO             K_LOWEST_APPLICATION_THREAD_PRIO

static K_THREAD_STACK_ARRAY_DEFINE(zt_stress_stacks,
				    ZT_CPU_LOAD_NUM_CPUS,
				    ZT_STRESS_STACK_SIZE);
static struct k_thread zt_stress_tcbs[ZT_CPU_LOAD_NUM_CPUS];
static k_tid_t         zt_stress_tids[ZT_CPU_LOAD_NUM_CPUS];

static volatile bool     zt_stress_running;
static uint32_t          zt_stress_ramp_ms;
static uint32_t          zt_stress_hold_ms;
static int64_t           zt_stress_start_ms;
static volatile uint32_t zt_stress_pct[ZT_CPU_LOAD_NUM_CPUS];

/* Busy-wait in small chunks with a k_yield() between each chunk.  This
 * keeps the core preemptible at chunk granularity (so higher-priority
 * threads/ISRs — uart_workqueue, gpi, shell — get scheduling points
 * even while this thread is "spinning") without ever touching
 * timeout_list via k_sleep() during the chunks themselves. */
#define ZT_STRESS_BUSY_CHUNK_US 1000U

static void zt_stress_busy_wait_chunked(uint32_t total_us)
{
	uint32_t remaining = total_us;

	while (remaining > 0U) {
		uint32_t step = (remaining > ZT_STRESS_BUSY_CHUNK_US)
				 ? ZT_STRESS_BUSY_CHUNK_US : remaining;

		k_busy_wait(step);
		remaining -= step;

		if (remaining > 0U) {
			k_yield();
		}
	}
}

static void zt_stress_worker(void *p1, void *p2, void *p3)
{
	ARG_UNUSED(p1);
	ARG_UNUSED(p2);
	int cpu_id = (int)(uintptr_t)p3;

	uint32_t ramp_ms    = zt_stress_ramp_ms;
	uint32_t hold_ms    = zt_stress_hold_ms;
	int64_t  t_start    = zt_stress_start_ms;
	int64_t  t_hold_end = t_start + ramp_ms + hold_ms;
	int64_t  t_end      = t_hold_end + ramp_ms;

	while (zt_stress_running) {
		int64_t now = k_uptime_get();

		if (now >= t_end) {
			break;
		}

		uint32_t pct;

		if (now < t_start + (int64_t)ramp_ms) {
			/* Phase 1: ramp 0% -> 100% */
			pct = (uint32_t)(((now - t_start) * 100) / ramp_ms);
		} else if (now < t_hold_end) {
			/* Phase 2: hold at 100% */
			pct = 100U;
		} else {
			/* Phase 3: ramp 100% -> 0% */
			int64_t remaining = t_end - now;
			pct = (uint32_t)((remaining * 100) / ramp_ms);
		}

		if (pct > 100U) {
			pct = 100U;
		}

		zt_stress_pct[cpu_id] = pct;

		uint32_t busy_us  = pct * (ZT_STRESS_SLICE_US / 100U);
		uint32_t sleep_us = ZT_STRESS_SLICE_US - busy_us;

		/* Zephyr's ARM arch timer (drivers/timer/arm_arch_timer.c) is
		 * a PER-CPU hardware resource: sys_clock_set_timeout() only
		 * programs/unmasks the calling CPU's own CNTP_CVAL/CNTP_CTL,
		 * and z_add_timeout() (kernel/timeout.c) only calls it when
		 * the new timeout becomes the head of the single, global
		 * timeout_list.  If every core's slice boundary lines up and
		 * all of them race into k_sleep() at once, whichever CPU
		 * loses the race never reprograms its own hardware timer,
		 * which can stall that CPU's tick servicing for the rest of
		 * the run.  Always reserving >= 1 ms (10 ticks @ 10 kHz) of
		 * real k_sleep() per 50 ms slice — even during HOLD_100% —
		 * keeps every core's timeout genuinely due soon and gives
		 * the scheduler/ISRs on that core a guaranteed, bounded gap
		 * every slice, instead of relying on a bare k_yield() loop
		 * (which never touches timeout_list at all) during the hold
		 * phase.
		 */
		if (sleep_us < 1000U) {
			sleep_us = 1000U;
			busy_us = ZT_STRESS_SLICE_US - sleep_us;
		}

		zt_stress_busy_wait_chunked(busy_us);
		k_sleep(K_USEC(sleep_us));
	}

	zt_stress_pct[cpu_id] = 0U;
	zt_stress_running = false;
}

static int zt_stress_start(const struct shell *sh, uint32_t ramp_s, uint32_t hold_s)
{
	if (zt_stress_running) {
		shell_warn(sh, "cpu_stress: already running (use 'cpu_stress stop' first)");
		return -EALREADY;
	}
	if (ramp_s == 0U) {
		shell_error(sh, "cpu_stress: <ramp_s> must be > 0");
		return -EINVAL;
	}

	zt_stress_ramp_ms  = ramp_s * 1000U;
	zt_stress_hold_ms  = hold_s * 1000U;
	zt_stress_start_ms = k_uptime_get();
	zt_stress_running  = true;

	for (int c = 0; c < ZT_CPU_LOAD_NUM_CPUS; c++) {
		zt_stress_pct[c] = 0U;

		/* Create each worker suspended (K_FOREVER) so it is NOT yet
		 * running when we pin it.  k_thread_cpu_pin() requires the
		 * target thread to be "prevented from running"
		 * (kernel/cpu_mask.c) — calling it on an already-running
		 * thread (e.g. from inside its own entry function) silently
		 * fails with -EINVAL and leaves the thread unpinned, letting
		 * all workers pile onto whichever core the scheduler
		 * happens to pick (typically CPU0, which also services all
		 * GIC SPI interrupts per arm_gic_write_irouter()). */
		zt_stress_tids[c] = k_thread_create(
			&zt_stress_tcbs[c],
			zt_stress_stacks[c],
			K_THREAD_STACK_SIZEOF(zt_stress_stacks[c]),
			zt_stress_worker,
			NULL, NULL, (void *)(uintptr_t)c,
			ZT_STRESS_PRIO,
			0,
			K_FOREVER);

#if defined(CONFIG_SCHED_CPU_MASK)
		(void)k_thread_cpu_pin(zt_stress_tids[c], c);
#endif

		/* Fixed-width name; cpu_id is assumed single-digit (<=9
		 * cores), which covers every current/planned target. */
		char tname[] = "zt_stress0";
		tname[sizeof(tname) - 2] = (char)('0' + (c % 10));
		(void)k_thread_name_set(zt_stress_tids[c], tname);

		k_thread_start(zt_stress_tids[c]);
	}

	shell_print(sh,
		"cpu_stress: started on %d CPU(s)  ramp_up=%us  hold_100%%=%us  "
		"ramp_down=%us  (total=%us)",
		ZT_CPU_LOAD_NUM_CPUS, ramp_s, hold_s, ramp_s,
		ramp_s * 2U + hold_s);

	return 0;
}

static int zt_stress_stop(const struct shell *sh)
{
	if (!zt_stress_running) {
		shell_print(sh, "cpu_stress: not running");
		return 0;
	}

	zt_stress_running = false;

	/* Workers check zt_stress_running at the top of each ~50 ms slice
	 * and exit on their own; join with a generous timeout so this
	 * command doesn't block indefinitely if a worker is deep inside a
	 * busy-wait chunk. */
	for (int c = 0; c < ZT_CPU_LOAD_NUM_CPUS; c++) {
		if (zt_stress_tids[c] != NULL) {
			(void)k_thread_join(&zt_stress_tcbs[c], K_MSEC(200));
			zt_stress_tids[c] = NULL;
		}
		zt_stress_pct[c] = 0U;
	}

	shell_print(sh, "cpu_stress: stopped");
	return 0;
}

static int cmd_cpu_stress(const struct shell *sh, size_t argc, char **argv)
{
	if (argc < 2) {
		return zt_stress_start(sh, ZT_STRESS_DEFAULT_RAMP_S, ZT_STRESS_DEFAULT_HOLD_S);
	}

	if (strcmp(argv[1], "start") == 0) {
		uint32_t ramp_s = ZT_STRESS_DEFAULT_RAMP_S;
		uint32_t hold_s = ZT_STRESS_DEFAULT_HOLD_S;

		if (argc >= 3) {
			ramp_s = (uint32_t)strtoul(argv[2], NULL, 10);
		}
		if (argc >= 4) {
			hold_s = (uint32_t)strtoul(argv[3], NULL, 10);
		}
		return zt_stress_start(sh, ramp_s, hold_s);
	}

	if (strcmp(argv[1], "stop") == 0) {
		return zt_stress_stop(sh);
	}

	if (strcmp(argv[1], "status") == 0) {
		if (!zt_stress_running) {
			shell_print(sh, "cpu_stress: not running");
			return 0;
		}

		int64_t now         = k_uptime_get();
		int64_t t_start     = zt_stress_start_ms;
		int64_t t_hold_end  = t_start + zt_stress_ramp_ms + zt_stress_hold_ms;
		int64_t t_end       = t_hold_end + zt_stress_ramp_ms;
		const char *phase;

		if (now < t_start + (int64_t)zt_stress_ramp_ms) {
			phase = "RAMP_UP";
		} else if (now < t_hold_end) {
			phase = "HOLD_100%";
		} else if (now < t_end) {
			phase = "RAMP_DOWN";
		} else {
			phase = "FINISHING";
		}

		shell_print(sh, "cpu_stress: running, phase=%s, elapsed=%lld ms",
			phase, (long long)(now - t_start));
		for (int c = 0; c < ZT_CPU_LOAD_NUM_CPUS; c++) {
			shell_print(sh, "  CPU%d target = %u%%", c, zt_stress_pct[c]);
		}
		return 0;
	}

	shell_error(sh, "cpu_stress: unknown subcommand '%s' "
		"(expected: start|stop|status)", argv[1]);
	return -EINVAL;
}

/* ── Shell command registration ──────────────────────────────────────────── */
SHELL_CMD_ARG_REGISTER(trace_start, NULL,
	"Enable tracing [<seconds>] — runs until buffer full or timeout",
	cmd_trace_start, 1, 1);

SHELL_CMD_REGISTER(trace_stop, NULL,
	"Disable tracing immediately",
	cmd_trace_stop);

SHELL_CMD_REGISTER(trace_status, NULL,
	"Print tracing state, buffer fill level, and timer status",
	cmd_trace_status);

SHELL_CMD_REGISTER(dump_traces, NULL,
	"Hexdump the CTF buffer window captured since trace_start",
	cmd_dump_traces);

SHELL_CMD_ARG_REGISTER(cpu_load, NULL,
	"Print current per-CPU load [<window_ms>] (default: 100 ms)",
	cmd_cpu_load, 1, 1);

#if defined(CONFIG_FILE_SYSTEM)
SHELL_CMD_ARG_REGISTER(trace_save, NULL,
	"Save CTF buffer to file [<path>] (default: " CONFIG_ZTRACER_SAVE_PATH ")",
	cmd_trace_save, 1, 1);
#endif

SHELL_CMD_ARG_REGISTER(cpu_stress, NULL,
	"Synthetic CPU load: cpu_stress [start [<ramp_s> [<hold_s>]]] | stop | status",
	cmd_cpu_stress, 1, 3);
