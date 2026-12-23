## Pull Request

**Description**
A clear and concise description of what this pull request does in `ztracer_probe_wasp`.

**Related Issue**
Link to the issue that this pull request addresses (e.g., `Fixes #123`).

**Type of Change**
Please delete options that are not relevant.
- Bug fix (non-breaking change which fixes an issue)
- New feature (non-breaking change which adds functionality, `perf_*` events, Kconfig, or shell commands)
- Breaking change (fix or feature that alters existing CTF event payloads/names, public API in `ztracer_probe_mod.h`, or board configs)
- Documentation / Configuration update

**Affected Components**
- [ ] Probe Monitor & Metrics (`src/ztracer_probe_mod.c`, `src/ztracer_probe_mod.h`)
- [ ] Frame-Pointer Callstack Walker (`src/ztracer_fp_walk.h`)
- [ ] Heap Profiling & Shadow Ledger (`__wrap_k_malloc` / `k_free` / `k_realloc`, `_zt_heap_shadow`)
- [ ] Function Instrumentation (`src/ztracer_fn_trace.c`, `ZT_FN_TRACE_TARGETS`)
- [ ] Shell Commands & CTF Dump/Save (`src/ztracer_shell_dump.c`, `src/gen_metadata_blob.py`, `src/ztracer_metadata.h`)
- [ ] Build & Board Configurations (`config/Kconfig`, `src/CMakeLists.txt`, `config/prj_*.conf`)

**Checklist**
- [ ] My code follows the style guidelines of this project and Zephyr RTOS conventions
- [ ] I have performed a self-review of my own code
- [ ] I have commented my code, particularly in hard-to-understand areas (e.g., FP walk validation, spinlock-guarded shadow operations, bit-packed CTF event args)
- [ ] All emitted `sys_trace_named_event` names are $\le$ 19 characters (`sizeof(name) <= 20`)
- [ ] Functions in the instrumentation or callstack-walk path are properly guarded (e.g., `no_instrument_function`, `__noinline`, `k_is_in_isr()`, `k_is_pre_kernel()`)
- [ ] Compile-time `#ifdef` guards match Kconfig dependencies across `ARM64`, `ARM` (32-bit), `SMP`, and `TRACING_BACKEND_RAM` / `UART`
- [ ] I have made corresponding changes to the documentation and board `.conf` files (`prj_balsam_apss_board.conf`, `prj_balsam_apss32_board.conf`, `prj_qemu_cortex_a53.conf`)
- [ ] My changes generate no new compiler or linker warnings
- [ ] I have verified the CTF trace output using `babeltrace2` with the generated `metadata` blob
- [ ] Any dependent changes (e.g., host visualizer or TSDL metadata updates) have been merged and published in downstream modules

**Additional Context**
Add any other context, `trace_status` output, `babeltrace2` verification logs, or RAM/stack footprint impacts here.

