# Copyright (c) 2024 Qualcomm Innovation Center, Inc. All rights reserved.
# SPDX-License-Identifier: BSD-3-Clause-Clear

#
# src/CMakeLists.txt — zTracer probe source
# Called via add_subdirectory(${CMAKE_CURRENT_SOURCE_DIR}/src ztracer_src)
# from the component's top-level CMakeLists.txt.

zephyr_library_named(ztracer)
zephyr_library_sources(ztracer_probe_mod.c)

# ── Embedded CTF metadata blob ──────────────────────────────────────────────
# Generates ztracer_metadata_blob.h from
# wasp_proc/zephyr/subsys/tracing/ctf/tsdl/metadata at build time
# (gen_metadata_blob.py), defining:
#     static const char         ztracer_metadata_blob[];
#     static const unsigned int ztracer_metadata_blob_len;
# include/ztracer_metadata.h wraps these behind a small accessor API.
# trace_save writes this blob to the target filesystem alongside ztrace.bin
# so the host never needs a checked-out Zephyr tree to locate the metadata
# when decoding with babeltrace2.
set(ZTRACER_METADATA_FILE
    ${ZEPHYR_BASE}/subsys/tracing/ctf/tsdl/metadata)
set(ZTRACER_METADATA_BLOB_H
    ${CMAKE_CURRENT_BINARY_DIR}/ztracer_metadata_blob.h)

add_custom_command(
    OUTPUT  ${ZTRACER_METADATA_BLOB_H}
    COMMAND ${PYTHON_EXECUTABLE}
            ${CMAKE_CURRENT_SOURCE_DIR}/gen_metadata_blob.py
            ${ZTRACER_METADATA_FILE}
            ${ZTRACER_METADATA_BLOB_H}
    DEPENDS ${ZTRACER_METADATA_FILE}
            ${CMAKE_CURRENT_SOURCE_DIR}/gen_metadata_blob.py
    COMMENT "zTracer: generating ztracer_metadata_blob.h from TSDL metadata"
)
add_custom_target(ztracer_metadata_blob_h DEPENDS ${ZTRACER_METADATA_BLOB_H})
add_dependencies(ztracer ztracer_metadata_blob_h)

# ztracer_metadata.h (in ../include) #includes the generated
# ztracer_metadata_blob.h by quoted name; expose the binary dir it lands in
# to the "ztracer" library's compile flags so that resolves.
zephyr_library_include_directories(${CMAKE_CURRENT_BINARY_DIR})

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
        $<$<COMPILE_LANGUAGE:C,CXX>:-include${CMAKE_CURRENT_SOURCE_DIR}/../include/ztracer_zephyr_compat.h>)
endif()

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

# ── ztest suites ─────────────────────────────────────────────────────────
# Exports ZTEST_SOURCES/ZTEST_INCLUDE_DIRS from tests/ztests/CMakeLists.txt.
# zTracer adds these directly to the "ztracer" zephyr_library via
# zephyr_library_sources()/zephyr_library_include_directories(), since
# zTracer itself is a zephyr_library, not an app-direct target.
if(CONFIG_ZTRACER_ZTEST)
    add_subdirectory(${CMAKE_CURRENT_SOURCE_DIR}/../tests/ztests
                      ${CMAKE_CURRENT_BINARY_DIR}/ztests)
    zephyr_library_sources(${ZTEST_SOURCES})
    zephyr_library_include_directories(${ZTEST_INCLUDE_DIRS})

    # Force-link each ZTEST_SUITE() registration out of the static
    # libztracer.a archive. ZTEST_SUITE(<suite>, ...) expands to a
    # file-scope STRUCT_SECTION_ITERABLE object whose only externally
    # visible symbol is "z_ztest_suite_node_stats_<suite_name>" -- with
    # nothing else in the "ztracer" library calling into any of the ztest
    # source files, the linker otherwise drops them even though they are
    # compiled into libztracer.a, so "ztest list-testsuites"/"run-testsuite"
    # never see them.
    zephyr_link_libraries(
        -Wl,-u,z_ztest_suite_node_stats_ztracer_lifecycle_suite
        -Wl,-u,z_ztest_suite_node_stats_ztracer_metadata_suite
        -Wl,-u,z_ztest_suite_node_stats_ztracer_fp_walk_suite
        -Wl,-u,z_ztest_suite_node_stats_ztracer_heap_suite
    )
endif()

# Force-link ztracer into the final ELF (not auto-linked in WASP app mode).
zephyr_link_libraries(-Wl,-u,ztracer_probe_mod_init)
if(CONFIG_ZTRACER_SHELL)
    zephyr_link_libraries(-Wl,-u,ztracer_shell_init)
endif()
target_link_libraries(${ZEPHYR_APP_NAME} PRIVATE ztracer)