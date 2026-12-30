cmake_minimum_required(VERSION 3.16)
project(redbot_pico_sim C)

if(NOT CMAKE_SYSTEM_NAME STREQUAL "Linux")
    message(FATAL_ERROR "The simulated Pico needs Linux (WSL works)")
endif()

set(CMAKE_C_STANDARD 11)
set(CMAKE_C_STANDARD_REQUIRED ON)

if(NOT FREERTOS_KERNEL_PATH AND DEFINED ENV{FREERTOS_KERNEL_PATH})
    set(FREERTOS_KERNEL_PATH "$ENV{FREERTOS_KERNEL_PATH}")
endif()
set(FREERTOS_KERNEL_PATH "${FREERTOS_KERNEL_PATH}" CACHE PATH "FreeRTOS kernel path" FORCE)
set(POSIX_PORT "${FREERTOS_KERNEL_PATH}/portable/ThirdParty/GCC/Posix")
if(NOT EXISTS "${POSIX_PORT}/port.c")
    message(FATAL_ERROR "Set FREERTOS_KERNEL_PATH to a FreeRTOS-Kernel checkout")
endif()

find_package(Threads REQUIRED)
find_package(Git QUIET)

set(GENERATED_DIR "${CMAKE_CURRENT_BINARY_DIR}/generated")
foreach(header
    hardware/i2c.h hardware/irq.h hardware/pio.h hardware/pwm.h hardware/uart.h
    hardware/watchdog.h pico/rand.h pico/stdlib.h
)
    file(WRITE "${GENERATED_DIR}/${header}" "#include \"pico_sim.h\"\n")
endforeach()

add_custom_target(redbot_firmware_version
    COMMAND "${CMAKE_COMMAND}"
        "-DSOURCE_DIR=${CMAKE_CURRENT_LIST_DIR}"
        "-DOUTPUT=${GENERATED_DIR}/redbot_version.h"
        "-DGIT_EXECUTABLE=${GIT_EXECUTABLE}"
        -P "${CMAKE_CURRENT_LIST_DIR}/../pico2_controller/cmake/redbot_version.cmake"
    BYPRODUCTS "${GENERATED_DIR}/redbot_version.h"
    VERBATIM
)

add_library(freertos_posix STATIC
    "${FREERTOS_KERNEL_PATH}/list.c"
    "${FREERTOS_KERNEL_PATH}/queue.c"
    "${FREERTOS_KERNEL_PATH}/tasks.c"
    "${FREERTOS_KERNEL_PATH}/portable/MemMang/heap_4.c"
    "${POSIX_PORT}/port.c"
    "${POSIX_PORT}/utils/wait_for_event.c"
)
target_include_directories(freertos_posix SYSTEM PUBLIC
    "${FREERTOS_KERNEL_PATH}/include" "${POSIX_PORT}"
)
target_include_directories(freertos_posix PUBLIC "${CMAKE_CURRENT_LIST_DIR}")
target_link_libraries(freertos_posix PUBLIC Threads::Threads)

set_source_files_properties(../pico2_controller/main.c PROPERTIES
    COMPILE_DEFINITIONS main=redbot_controller_main
)
foreach(target redbot_pico_sim redbot_pico_sim_stall)
    add_executable(${target}
        pico_sim.c
        ../pico2_controller/main.c
        ../drivers/hcsr04.c
        ../drivers/ina260.c
        ../drivers/mcp23017.c
        ../drivers/mpu6050.c
        ../drivers/sht4x.c
        ../src/bench_protocol.c
        ../src/drop_off_guard.c
        ../src/hbridge.c
        ../src/obstacle_guard.c
        ../src/packet_protocol.c
        ../src/watchdog.c
    )
    add_dependencies(${target} redbot_firmware_version)
    target_include_directories(${target} PRIVATE
        ../include ../drivers ../rp2350 "${GENERATED_DIR}"
    )
    target_compile_options(${target} PRIVATE -Wall -Wextra -Werror)
    target_link_libraries(${target} PRIVATE freertos_posix m)
endforeach()
target_compile_definitions(redbot_pico_sim_stall PRIVATE REDBOT_STALL_TEST)
