---
name: Feature request
about: Suggest an idea for ztracer_probe_wasp
title: '[FEAT] '
labels: 'enhancement'
assignees: ''

---

**Is your feature request related to a problem? Please describe.**
A clear and concise description of what the problem or limitation is. Ex. I'm unable to track standard C library `malloc()`/`calloc()` allocations alongside `k_malloc()`, or `ztracer_probe_mod_set_load_threshold()` is currently a no-op stub.

**Describe the solution you'd like**
A clear and concise description of what you want to happen, including:
- New or updated `perf_*` CTF named events (note: event names must obey `BUILD_ASSERT(sizeof(name) <= 20)` / max 19 characters)
- New Kconfig options in `config/Kconfig` or CMake rules in `src/CMakeLists.txt` (e.g., linker `--wrap` flags or `-finstrument-functions` targets)
- Changes to `zt_monitor_fn` intents, heap shadow table (`_zt_heap_shadow`), frame-pointer walker (`ztracer_fp_walk.h`), or shell commands (`trace_start`, `trace_stop`, `trace_status`, `dump_traces`, `trace_save`)

**Describe alternatives you've considered**
A clear and concise description of any alternative solutions or features you've considered (e.g., using Zephyr native tracing hooks vs. custom `sys_trace_named_event` emissions, hardware PMU counters vs. `k_cycle_get_64()`).

**Additional context**
Add any other context, target architecture constraints (`CONFIG_ARM64` vs `CONFIG_ARM`, `CONFIG_MMU`, `CONFIG_SMP`), memory/stack overhead considerations, or TSDL metadata requirements here.

