# SPDX-License-Identifier: BSD-3-Clause
#
# config/CMakeLists.txt — zTracer component entry point
#
# Called by wasp-sdk/CMakeLists.txt via:
#   add_subdirectory(${config_dir} ${this_comp})
#
# Source compilation is triggered from wasp-sdk/wasp/config/CMakeLists.txt:
#   add_subdirectory_ifdef(CONFIG_ZTRACER_PROBE_MOD_ENABLED
#       ${QC_BUILD_ROOT}/applications/zTracer/src ztracer_src)