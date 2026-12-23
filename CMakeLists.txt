# Copyright (c) 2024 Qualcomm Innovation Center, Inc. All rights reserved.
# SPDX-License-Identifier: BSD-3-Clause-Clear

#
# CMakeLists.txt — zTracer component root
#
# Entry point for the zTracer application component. Called by
# config/CMakeLists.txt via add_subdirectory_ifdef(CONFIG_ZTRACER_PROBE_MOD_ENABLED).
#
# Exposes the component's public headers (include/) globally, then descends
# into src/ for the actual library target and sources.

zephyr_include_directories(${CMAKE_CURRENT_SOURCE_DIR}/include)

add_subdirectory(${CMAKE_CURRENT_SOURCE_DIR}/src ztracer_src)