# Copyright (c) 2024 Qualcomm Innovation Center, Inc. All rights reserved.
# SPDX-License-Identifier: BSD-3-Clause-Clear

cmake_minimum_required(VERSION 3.20.0)

find_package(Zephyr REQUIRED HINTS $ENV{ZEPHYR_BASE})
project(zTracer VERSION 1.0.0)

# Add module subdirectories
# smp_module has been merged into zephyr_app_profiler and zephyr_tracer.
# Both modules handle both Design 1 (single CPU) and Design 2 (SMP)
# internally via #if defined(CONFIG_SMP) guards.
add_subdirectory(ztracer_probe)

# ── Workload generator (optional, for local testing only) ────────────────────
# When CONFIG_ZEPHYR_APP_PROFILER_ENABLED=y, the workload generator is compiled
# and app_main.c provides the main() entry point (which starts the profiler).
# When CONFIG_ZEPHYR_APP_PROFILER_ENABLED=n, only ztracer_probe runs with
# the minimal main.c entry point.
if(CONFIG_ZEPHYR_APP_PROFILER_ENABLED)
    add_subdirectory(zephyr_app_profiler)
    target_sources(app PRIVATE zephyr_app_profiler/app_main.c)
else()
    target_sources(app PRIVATE main.c)
endif()

# ── Dummy real-life scenario modules (demo only — delete after demo) ─────────
if(CONFIG_DUMMY_APPS_ENABLED)
    add_subdirectory(../dummy_apps ${CMAKE_BINARY_DIR}/dummy_apps)
endif()
