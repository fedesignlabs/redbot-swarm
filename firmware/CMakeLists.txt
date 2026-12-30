cmake_minimum_required(VERSION 3.16)

project(redbot_firmware_core C)

include(CTest)

set(CMAKE_C_STANDARD 11)
set(CMAKE_C_STANDARD_REQUIRED ON)

add_library(redbot_firmware_core
    drivers/hcsr04.c
    drivers/ina260.c
    drivers/mcp23017.c
    drivers/mpu6050.c
    drivers/sht4x.c
    src/bench_protocol.c
    src/drop_off_guard.c
    src/hbridge.c
    src/obstacle_guard.c
    src/packet_protocol.c
    src/pid.c
    src/watchdog.c
)

target_include_directories(redbot_firmware_core
    PUBLIC include drivers
)

if(BUILD_TESTING)
    enable_testing()

    add_executable(test_firmware_core
        tests/test_firmware_core.c
    )
    target_link_libraries(test_firmware_core PRIVATE redbot_firmware_core)
    add_test(NAME firmware_core COMMAND test_firmware_core)
    set_tests_properties(firmware_core PROPERTIES
        WORKING_DIRECTORY "${CMAKE_CURRENT_SOURCE_DIR}/.."
    )
endif()
