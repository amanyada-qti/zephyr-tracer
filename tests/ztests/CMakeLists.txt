# Copyright (c) 2024 Qualcomm Innovation Center, Inc. All rights reserved.
# SPDX-License-Identifier: BSD-3-Clause-Clear

# tests/ztests/CMakeLists.txt -- zTracer ztest suites.
#
# Exports ZTEST_SOURCES / ZTEST_INCLUDE_DIRS to the caller's scope
# (src/CMakeLists.txt, under if(CONFIG_ZTRACER_ZTEST)), which adds these
# directly to the "ztracer" zephyr_library via
# zephyr_library_sources()/zephyr_library_include_directories().

cmake_minimum_required(VERSION 3.20)

set(ZTEST_INCLUDE_DIRS
    ${CMAKE_CURRENT_SOURCE_DIR}/../../include
    PARENT_SCOPE
)

set(ZTEST_SOURCES
    ${CMAKE_CURRENT_SOURCE_DIR}/test_ztracer_lifecycle.c
    ${CMAKE_CURRENT_SOURCE_DIR}/test_ztracer_metadata.c
    ${CMAKE_CURRENT_SOURCE_DIR}/test_ztracer_fp_walk.c
    ${CMAKE_CURRENT_SOURCE_DIR}/test_ztracer_heap_profile.c
    PARENT_SCOPE
)

message(STATUS "zTracer ZTests: sources and include dirs exported to parent scope")