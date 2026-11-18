# SPDX-License-Identifier: BSD-3-Clause
#
# src/CMakeLists.txt — zTracer probe source
# Called via add_subdirectory_ifdef(CONFIG_ZTRACER_PROBE_MOD_ENABLED ...).

zephyr_library_named(ztracer)
zephyr_library_sources(ztracer_probe_mod.c)

# Shell commands (trace_start, trace_stop, trace_status, trace_save)
if(CONFIG_ZTRACER_SHELL)
    zephyr_library_sources(ztracer_shell_dump.c)
endif()

# Function entry/exit trace hooks (-finstrument-functions on synx target)
if(CONFIG_ZTRACER_FN_TRACE_APP)
    zephyr_library_sources(ztracer_fn_trace.c)

    set(ZT_FN_TRACE_TARGETS synx)
    foreach(_zt_tgt ${ZT_FN_TRACE_TARGETS})
        if(TARGET ${_zt_tgt})
            get_target_property(_zt_imp ${_zt_tgt} IMPORTED)
            if(NOT _zt_imp)
                target_compile_options(${_zt_tgt} PRIVATE -finstrument-functions)
                message(STATUS "zTracer fn_trace: instrumenting ${_zt_tgt}")
            else()
                message(WARNING "zTracer fn_trace: ${_zt_tgt} is prebuilt; skipping.")
            endif()
        else()
            message(WARNING "zTracer fn_trace: target '${_zt_tgt}' not found. "
                "Check that synx-driver appears before zTracer in ZEPHYR_APP_AREA.")
        endif()
    endforeach()

    # Force hook symbols into the final ELF.
    zephyr_link_libraries(
        -Wl,-u,__cyg_profile_func_enter
        -Wl,-u,__cyg_profile_func_exit)
endif()

# Zephyr v4.4 Clang workaround: forward-declare struct zvfs_pollfd.
# Remove once core-zephyr fixes tracing_ctf.h.
if(CONFIG_TRACING_CTF)
    zephyr_compile_options(
        $<$<COMPILE_LANGUAGE:C,CXX>:-include${CMAKE_CURRENT_SOURCE_DIR}/ztracer_zephyr_compat.h>)
endif()

zephyr_library_include_directories(${CMAKE_CURRENT_SOURCE_DIR})

if(CONFIG_TRACING_BACKEND_RAM)
    zephyr_library_include_directories(${ZEPHYR_BASE}/subsys/tracing/include)
endif()

# AArch32: request leaf frame-pointer preservation explicitly.
if(CONFIG_FRAME_POINTER AND CONFIG_ARM AND NOT CONFIG_ARM64)
    zephyr_cc_option(-mno-omit-leaf-frame-pointer)
endif()

# Heap profiler: redirect k_malloc/k_free/k_realloc via linker --wrap.
if(CONFIG_ZTRACER_HEAP_PROFILE)
    zephyr_ld_options(
        -Wl,--wrap=k_malloc
        -Wl,--wrap=k_free
        -Wl,--wrap=k_realloc
    )
endif()

# Force-link ztracer into the final ELF (not auto-linked in WASP app mode).
zephyr_link_libraries(-Wl,-u,ztracer_probe_mod_init)
if(CONFIG_ZTRACER_SHELL)
    zephyr_link_libraries(-Wl,-u,ztracer_shell_init)
endif()
target_link_libraries(${ZEPHYR_APP_NAME} PRIVATE ztracer)