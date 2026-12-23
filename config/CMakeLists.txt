# Copyright (c) 2024 Qualcomm Innovation Center, Inc. All rights reserved.
# SPDX-License-Identifier: BSD-3-Clause-Clear

#
# config/CMakeLists.txt — zTracer component entry point
# Called by wasp-sdk via add_subdirectory(<component>/config).
#
# Guards inclusion of the component's top-level CMakeLists.txt based on
# CONFIG_ZTRACER_PROBE_MOD_ENABLED, rather than wrapping the contents of
# that file in if().

add_subdirectory_ifdef(CONFIG_ZTRACER_PROBE_MOD_ENABLED
    ${CMAKE_CURRENT_SOURCE_DIR}/.. ztracer_root)
