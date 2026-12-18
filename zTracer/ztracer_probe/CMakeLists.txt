# Copyright (c) 2024 Qualcomm Innovation Center, Inc. All rights reserved.
# SPDX-License-Identifier: BSD-3-Clause-Clear


if(CONFIG_ZTRACER_PROBE_MOD_ENABLED)
    target_sources(app PRIVATE
        ${CMAKE_CURRENT_SOURCE_DIR}/ztracer_probe_mod.c
    )
    target_include_directories(app PUBLIC
        ${CMAKE_CURRENT_SOURCE_DIR}
    )
endif()

# ── Function entry/exit trace hooks ──────────────────────────────────────────
# Compiled whenever any FN_TRACE tier is active.
# The hooks use __attribute__((no_instrument_function)) so they are never
# re-instrumented by GCC, preventing any recursion at the compiler level.
if(CONFIG_ZTRACER_FN_TRACE_APP OR CONFIG_ZTRACER_FN_TRACE_ALL)
    target_sources(app PRIVATE
        ${CMAKE_CURRENT_SOURCE_DIR}/ztracer_fn_trace.c
    )
endif()

# Tier 2: instrument all app code except the kernel and the probe itself.
# The exclude-file-list prevents the Zephyr kernel and probe from being
# instrumented, keeping the event rate manageable.
if(CONFIG_ZTRACER_FN_TRACE_ALL)
    target_compile_options(app PRIVATE
        -finstrument-functions
        "-finstrument-functions-exclude-file-list=/zephyr/kernel/,/zephyr/lib/,/zephyr/subsys/,/ztracer_probe/"
    )
endif()

# ── Per-thread heap tracking via linker --wrap ───────────────────────────────
# Intercepts k_malloc / k_free / k_realloc at link time.
# Zero Zephyr source changes required.
#
# Coverage:
#   k_malloc        → __wrap_k_malloc  (direct)
#   k_free          → __wrap_k_free    (direct)
#   k_calloc        → calls k_malloc internally → __wrap_k_malloc fires
#   k_realloc(NULL,size) → calls k_malloc internally → __wrap_k_malloc fires
#   k_realloc(ptr,0)    → calls k_free  internally → __wrap_k_free  fires
#   k_realloc(ptr,size) → calls sys_heap_realloc directly → __wrap_k_realloc
#
# IMPORTANT: target_link_options(app PRIVATE ...) does NOT reach the final
# link step in Zephyr. The 'app' target produces libapp.a (a static archive).
# The final ELF is linked by the 'zephyr' target. Linker flags on 'app PRIVATE'
# are silently dropped at final link time.
# zephyr_ld_options() is the correct Zephyr CMake API — it adds flags directly
# to the final linker invocation (zephyr/CMakeLists.txt target_link_options).
if(CONFIG_FRAME_POINTER)
    zephyr_ld_options(
        -Wl,--wrap=k_malloc
        -Wl,--wrap=k_free
        -Wl,--wrap=k_realloc
    )
endif()
