cmake_minimum_required(VERSION 3.16)

# == DO NOT EDIT THE FOLLOWING LINES for the Raspberry Pi Pico VS Code Extension to work ==
if(WIN32)
    set(USERHOME $ENV{USERPROFILE})
else()
    set(USERHOME $ENV{HOME})
endif()
set(sdkVersion 2.3.1)
set(toolchainVersion 15_2_Rel1)
set(picotoolVersion 2.3.1)
set(picoVscode ${USERHOME}/.pico-sdk/cmake/pico-vscode.cmake)
if (EXISTS ${picoVscode})
    include(${picoVscode})
endif()
# ====================================================================================

option(PICO_NO_PICOTOOL "Skip the SDK's host-side picotool build" ON)
set(PICO_BOARD pico2_w CACHE STRING "Pico board")
if(NOT PICO_BOARD STREQUAL "pico2" AND NOT PICO_BOARD STREQUAL "pico2_w")
    message(FATAL_ERROR "The bench controller supports pico2 and pico2_w only")
endif()
include(../cmake/pico_sdk_import.cmake)
project(redbot_pico2_bench_controller C CXX ASM)
set(CMAKE_C_STANDARD 11)
set(CMAKE_C_STANDARD_REQUIRED ON)
pico_sdk_init()

if(NOT FREERTOS_KERNEL_PATH AND DEFINED ENV{FREERTOS_KERNEL_PATH})
    set(FREERTOS_KERNEL_PATH "$ENV{FREERTOS_KERNEL_PATH}")
endif()
set(FREERTOS_KERNEL_PATH "${FREERTOS_KERNEL_PATH}" CACHE PATH "FreeRTOS kernel path" FORCE)
set(FREERTOS_CONFIG_FILE_DIRECTORY "${CMAKE_CURRENT_LIST_DIR}")
set(FREERTOS_PICO_PORT
    "${FREERTOS_KERNEL_PATH}/portable/ThirdParty/Community-Supported-Ports/GCC/RP2350_ARM_NTZ"
)
if(NOT EXISTS "${FREERTOS_PICO_PORT}/CMakeLists.txt")
    message(FATAL_ERROR
        "Set FREERTOS_KERNEL_PATH to a FreeRTOS kernel with the RP2350 ARM port"
    )
endif()
add_subdirectory("${FREERTOS_PICO_PORT}" freertos)

add_executable(redbot_pico2_bench_controller
    main.c
    ../drivers/hcsr04.c
    ../drivers/ina260.c
    ../drivers/mcp23017.c
    ../drivers/mpu6050.c
    ../drivers/sht4x.c
    ../rp2350/quadrature_encoder.c
    ../src/bench_protocol.c
    ../src/drop_off_guard.c
    ../src/hbridge.c
    ../src/obstacle_guard.c
    ../src/packet_protocol.c
    ../src/watchdog.c
)
pico_generate_pio_header(redbot_pico2_bench_controller
    "${CMAKE_CURRENT_LIST_DIR}/../rp2350/quadrature_encoder.pio"
)
option(REDBOT_STALL_TEST "Stall the uart task on a button press (bench test only)" OFF)
if(REDBOT_STALL_TEST)
    target_compile_definitions(redbot_pico2_bench_controller PRIVATE REDBOT_STALL_TEST)
endif()
find_package(Git QUIET)
set(REDBOT_GENERATED_DIR "${CMAKE_CURRENT_BINARY_DIR}/generated")
add_custom_target(redbot_firmware_version
    COMMAND "${CMAKE_COMMAND}"
        "-DSOURCE_DIR=${CMAKE_CURRENT_LIST_DIR}"
        "-DOUTPUT=${REDBOT_GENERATED_DIR}/redbot_version.h"
        "-DGIT_EXECUTABLE=${GIT_EXECUTABLE}"
        -P "${CMAKE_CURRENT_LIST_DIR}/cmake/redbot_version.cmake"
    BYPRODUCTS "${REDBOT_GENERATED_DIR}/redbot_version.h"
    VERBATIM
)
add_dependencies(redbot_pico2_bench_controller redbot_firmware_version)
target_include_directories(redbot_pico2_bench_controller PRIVATE
    ../include ../drivers ../rp2350 "${REDBOT_GENERATED_DIR}"
)
target_link_libraries(redbot_pico2_bench_controller PRIVATE
    pico_stdlib pico_rand hardware_i2c hardware_irq hardware_pio hardware_pwm hardware_uart hardware_watchdog FreeRTOS-Kernel-Heap4
)
pico_enable_stdio_usb(redbot_pico2_bench_controller 0)
pico_enable_stdio_uart(redbot_pico2_bench_controller 0)
pico_add_extra_outputs(redbot_pico2_bench_controller)
