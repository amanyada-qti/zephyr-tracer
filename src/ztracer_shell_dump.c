/* SPDX-License-Identifier: BSD-3-Clause */
/*
 * zTracer shell commands — RAM backend
 *
 * Commands:
 *   trace_start [<seconds>]  — enable tracing; auto-stops after <seconds> or when full
 *   trace_stop               — disable tracing
 *   trace_status             — show buffer fill level
 *   dump_traces              — hexdump the CTF buffer to the console
 *   trace_save [<path>]      — save CTF buffer to filesystem
 *                              (default: CONFIG_ZTRACER_SAVE_PATH = /data:/logs/ztrace.bin)
 *
 * Only compiled when CONFIG_ZTRACER_SHELL=y (= SHELL && TRACING_BACKEND_RAM).
 */

#define DISABLE_SYSCALL_TRACING

#include <zephyr/shell/shell.h>
#include <zephyr/kernel.h>
#include <zephyr/init.h>
#include <stdlib.h>                 /* strtoul (A12) */
#include <string.h>                 /* strrchr, strncpy, snprintf helpers */
#include <tracing_core.h>           /* is_tracing_enabled(), tracing_cmd_handle() */
#if defined(CONFIG_FILE_SYSTEM)
#include <zephyr/fs/fs.h>           /* fs_open, fs_write, fs_close */
#include "ztracer_metadata.h"       /* embedded CTF TSDL metadata blob */
#endif

/* ── RAM buffer (defined in tracing_backend_ram.c) ──────────────────────── */
extern uint8_t ram_tracing[CONFIG_RAM_TRACING_BUFFER_SIZE];

/* ── Module state ────────────────────────────────────────────────────────── */
static struct k_timer  trace_auto_stop_timer;
static bool            trace_started_once;   /* true after first trace_start */
static uint32_t        trace_start_offset;   /* fill level at trace_start    */

/* ── Fill-level helper ───────────────────────────────────────────────────── */
/*
 * Returns the number of bytes written to ram_tracing[] since boot.
 * tracing_backend_ram_init() zeroes the whole buffer, so the first
 * non-zero byte from the end marks the boundary.
 *
 * NOTE: this is an approximation.  A CTF event that happens to end with
 * a zero byte would cause a slight undercount.  For status reporting and
 * auto-stop detection this is acceptable.
 */
static uint32_t trace_fill_level(void)
{
	for (int32_t i = (int32_t)CONFIG_RAM_TRACING_BUFFER_SIZE - 1; i >= 0; i--) {
		if (ram_tracing[i] != 0) {
			return (uint32_t)(i + 1);
		}
	}
	return 0;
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

	if (trace_started_once) {
		shell_warn(sh,
			"trace_start: WARNING — buffer was not reset (no kernel change).\n"
			"  New events will append after the previous window.\n"
			"  Reboot to start fresh.");
	}

	trace_start_offset = trace_fill_level();
	trace_started_once = true;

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

	shell_print(sh,
		"trace_status:\n"
		"  state       = %s\n"
		"  used        = %u / %u bytes (%u%%)\n"
		"  free        = %u bytes\n"
		"  buffer full = %s\n"
		"  auto-stop   = %s\n"
		"  started     = %s",
		is_tracing_enabled() ? "ENABLED" : "DISABLED",
		used, total, pct,
		free_bytes,
		trace_buffer_full() ? "YES" : "no",
		timer_active ? "pending" : "not set",
		trace_started_once ? "yes (once this boot)" : "not yet");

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

#if defined(CONFIG_FILE_SYSTEM)
SHELL_CMD_ARG_REGISTER(trace_save, NULL,
	"Save CTF buffer to file [<path>] (default: " CONFIG_ZTRACER_SAVE_PATH ")",
	cmd_trace_save, 1, 1);
#endif
