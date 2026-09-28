# SPDX-License-Identifier: Apache-2.0
#
# dummy_apps/CMakeLists.txt
# Demo modules — completely independent of ztracer_probe and zephyr_app_profiler.
# Delete this entire dummy_apps/ directory after demo.

if(CONFIG_DUMMY_CAMERA_ENABLED)
    target_sources(app PRIVATE
        ${CMAKE_CURRENT_SOURCE_DIR}/dummy_camera/dummy_camera.c
    )
    target_include_directories(app PUBLIC
        ${CMAKE_CURRENT_SOURCE_DIR}/dummy_camera
    )
endif()

if(CONFIG_DUMMY_AUDIO_ENABLED)
    target_sources(app PRIVATE
        ${CMAKE_CURRENT_SOURCE_DIR}/dummy_audio/dummy_audio.c
    )
    target_include_directories(app PUBLIC
        ${CMAKE_CURRENT_SOURCE_DIR}/dummy_audio
    )
endif()

if(CONFIG_DUMMY_NETWORK_ENABLED)
    target_sources(app PRIVATE
        ${CMAKE_CURRENT_SOURCE_DIR}/dummy_network/dummy_network.c
    )
    target_include_directories(app PUBLIC
        ${CMAKE_CURRENT_SOURCE_DIR}/dummy_network
    )
endif()

if(CONFIG_DUMMY_DISPLAY_ENABLED)
    target_sources(app PRIVATE
        ${CMAKE_CURRENT_SOURCE_DIR}/dummy_display/dummy_display.c
    )
    target_include_directories(app PUBLIC
        ${CMAKE_CURRENT_SOURCE_DIR}/dummy_display
    )
endif()

if(CONFIG_DUMMY_SENSOR_ENABLED)
    target_sources(app PRIVATE
        ${CMAKE_CURRENT_SOURCE_DIR}/dummy_sensor/dummy_sensor.c
    )
    target_include_directories(app PUBLIC
        ${CMAKE_CURRENT_SOURCE_DIR}/dummy_sensor
    )
endif()

if(CONFIG_DUMMY_SYNC_ENABLED)
    target_sources(app PRIVATE
        ${CMAKE_CURRENT_SOURCE_DIR}/dummy_sync/dummy_sync.c
    )
    target_include_directories(app PUBLIC
        ${CMAKE_CURRENT_SOURCE_DIR}/dummy_sync
    )
endif()

if(CONFIG_DUMMY_MEM_TEST_ENABLED)
    target_sources(app PRIVATE
        ${CMAKE_CURRENT_SOURCE_DIR}/dummy_mem_test/dummy_mem_test.c
    )
    target_include_directories(app PUBLIC
        ${CMAKE_CURRENT_SOURCE_DIR}/dummy_mem_test
    )
endif()
