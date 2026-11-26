# SPDX-License-Identifier: BSD-3-Clause
#
# config/CMakeLists.txt — zTracer component entry point
# Called by wasp-sdk via add_subdirectory(<component>/config).

add_subdirectory_ifdef(CONFIG_ZTRACER_PROBE_MOD_ENABLED
    ${CMAKE_CURRENT_SOURCE_DIR}/../src ztracer_src)