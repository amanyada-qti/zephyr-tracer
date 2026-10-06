# SPDX-License-Identifier: Apache-2.0
#
# dummy_apps/CMakeLists.txt
# Demo modules — completely independent of ztracer_probe and zephyr_app_profiler.
# Delete this entire dummy_apps/ directory after demo.

# ── Collect enabled source files ─────────────────────────────────────────────
# Sources are collected into _DUMMY_SRCS so that -finstrument-functions can be
# applied per-file (Tier 1 function tracing) without affecting the rest of the
# application.  Each source is also added to the app target as before.

set(_DUMMY_SRCS "")

if(CONFIG_DUMMY_CAMERA_ENABLED)
    set(_src ${CMAKE_CURRENT_SOURCE_DIR}/dummy_camera/dummy_camera.c)
    target_sources(app PRIVATE ${_src})
    target_include_directories(app PUBLIC ${CMAKE_CURRENT_SOURCE_DIR}/dummy_camera)
    list(APPEND _DUMMY_SRCS ${_src})
endif()

if(CONFIG_DUMMY_AUDIO_ENABLED)
    set(_src ${CMAKE_CURRENT_SOURCE_DIR}/dummy_audio/dummy_audio.c)
    target_sources(app PRIVATE ${_src})
    target_include_directories(app PUBLIC ${CMAKE_CURRENT_SOURCE_DIR}/dummy_audio)
    list(APPEND _DUMMY_SRCS ${_src})
endif()

if(CONFIG_DUMMY_NETWORK_ENABLED)
    set(_src ${CMAKE_CURRENT_SOURCE_DIR}/dummy_network/dummy_network.c)
    target_sources(app PRIVATE ${_src})
    target_include_directories(app PUBLIC ${CMAKE_CURRENT_SOURCE_DIR}/dummy_network)
    list(APPEND _DUMMY_SRCS ${_src})
endif()

if(CONFIG_DUMMY_DISPLAY_ENABLED)
    set(_src ${CMAKE_CURRENT_SOURCE_DIR}/dummy_display/dummy_display.c)
    target_sources(app PRIVATE ${_src})
    target_include_directories(app PUBLIC ${CMAKE_CURRENT_SOURCE_DIR}/dummy_display)
    list(APPEND _DUMMY_SRCS ${_src})
endif()

if(CONFIG_DUMMY_SENSOR_ENABLED)
    set(_src ${CMAKE_CURRENT_SOURCE_DIR}/dummy_sensor/dummy_sensor.c)
    target_sources(app PRIVATE ${_src})
    target_include_directories(app PUBLIC ${CMAKE_CURRENT_SOURCE_DIR}/dummy_sensor)
    list(APPEND _DUMMY_SRCS ${_src})
endif()

if(CONFIG_DUMMY_SYNC_ENABLED)
    set(_src ${CMAKE_CURRENT_SOURCE_DIR}/dummy_sync/dummy_sync.c)
    target_sources(app PRIVATE ${_src})
    target_include_directories(app PUBLIC ${CMAKE_CURRENT_SOURCE_DIR}/dummy_sync)
    list(APPEND _DUMMY_SRCS ${_src})
endif()

if(CONFIG_DUMMY_MEM_TEST_ENABLED)
    set(_src ${CMAKE_CURRENT_SOURCE_DIR}/dummy_mem_test/dummy_mem_test.c)
    target_sources(app PRIVATE ${_src})
    target_include_directories(app PUBLIC ${CMAKE_CURRENT_SOURCE_DIR}/dummy_mem_test)
    list(APPEND _DUMMY_SRCS ${_src})
endif()

# ── Tier 1 function entry/exit tracing ───────────────────────────────────────
# When CONFIG_ZTRACER_FN_TRACE_APP=y, apply -finstrument-functions ONLY to
# dummy_network.c — the net_rx/net_tx call-chain demo.
#
# Rationale: high-frequency threads (cam_encoder, cam_isp, aud_decoder, etc.)
# generate thousands of perf_fn_enter/exit events per second.  Instrumenting
# all of dummy_apps/ floods the async trace buffer, causing perf_tid_map and
# perf_cs_thread events to be dropped — resulting in unresolved thread names
# and an empty CPU Flame Graph.  Scoping to a single file keeps the event
# rate bounded and leaves all other threads unaffected.
#
# IMPORTANT: set_source_files_properties() must use DIRECTORY ${CMAKE_SOURCE_DIR}
# because the 'app' target is defined in the parent (zTracer/) directory scope.
# Without DIRECTORY, the property is set in the dummy_apps/ scope and is
# invisible to the app target — the flag is silently dropped from compile commands.
if(CONFIG_ZTRACER_FN_TRACE_APP AND CONFIG_DUMMY_NETWORK_ENABLED)
    set(_NET_SRC
        ${CMAKE_CURRENT_SOURCE_DIR}/dummy_network/dummy_network.c)
    set_source_files_properties(${_NET_SRC}
        DIRECTORY ${CMAKE_SOURCE_DIR}
        PROPERTIES COMPILE_OPTIONS "-finstrument-functions")
endif()
