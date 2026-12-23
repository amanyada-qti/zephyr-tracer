---
name: Bug report
about: Create a report to help us improve ztracer_probe_wasp
title: '[BUG] '
labels: 'bug'
assignees: ''

---

**Describe the bug**
A clear and concise description of what the bug is (e.g., RAM buffer auto-stop failure, corrupted CTF packet emission, frame-pointer walk crash, heap shadow table overflow).

**To Reproduce**
Steps to reproduce the behavior:
1. Build with board config '...' (e.g., `prj_balsam_apss_board.conf`, `prj_balsam_apss32_board.conf`, `prj_qemu_cortex_a53.conf`)
2. Enable Kconfig options '....' (e.g., `CONFIG_ZTRACER_PROBE_MOD_ENABLED=y`, `CONFIG_ZTRACER_HEAP_PROFILE=y`)
3. Run shell command or trigger workload '....' (e.g., `trace_start 10`, `trace_stop`, `trace_save`, `dump_traces`)
4. Decode trace with `babeltrace2 ctf/` or inspect console output and see error

**Expected behavior**
A clear and concise description of what you expected to happen (e.g., expected `perf_*` CTF events emitted, clean trace stop upon reaching buffer threshold, accurate callstack frames).

**Trace Output / Console Logs**
If applicable, add console logs (`printk` / shell output), `trace_status` output, or decoded `babeltrace2` CTF event snippets to help explain your problem.

**Target Environment (please complete the following information):**
 - Board / Target: [e.g. Balsam APSS 64-bit, Balsam APSS32, QEMU Cortex-A53]
 - Architecture: [e.g. ARM64, ARM32, SMP (`CONFIG_MP_MAX_NUM_CPUS`)]
 - Tracing Mode & Backend: [e.g. `CONFIG_TRACING_SYNC` + `CONFIG_TRACING_BACKEND_RAM`, `CONFIG_TRACING_ASYNC` + `CONFIG_TRACING_BACKEND_UART`]
 - Zephyr Version / Toolchain: [e.g. Zephyr v3.x, Zephyr SDK 0.16]

**zTracer Configuration (please complete the following information):**
 - Active Subsystems: [e.g. `ZTRACER_FP_WALK`, `ZTRACER_HEAP_PROFILE`, `ZTRACER_HEAP_LEDGER`, `ZTRACER_FN_TRACE_APP`, `ZTRACER_SHELL`, `ZTRACER_BOOT_TIME_ENABLE`]
 - Monitor Thread Settings: [e.g. `STACK_SIZE=4096`, `CPU_LOAD_MONITOR_PRIO=10`, `CPU_LOAD_INTERVAL_MS=1000`]
 - RAM Buffer Size (`CONFIG_RAM_TRACING_BUFFER_SIZE`): [e.g. 2097152]

**Additional context**
Add any other context about the problem here (e.g., whether MMU or HW stack protection is enabled, custom `ZT_FN_TRACE_TARGETS`, or thread count exceeding `ZT_MAX_THREADS=50`).

