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
cmake_minimum_required(VERSION 3.16)

option(PICO_NO_PICOTOOL "Skip the SDK's host-side picotool build" ON)

set(PICO_BOARD pico2_w CACHE STRING "Pico board")
include(../cmake/pico_sdk_import.cmake)

project(redbot_hardware_check C CXX ASM)
set(CMAKE_C_STANDARD 11)
set(CMAKE_C_STANDARD_REQUIRED ON)

pico_sdk_init()

add_executable(redbot_hardware_check
    main.c
    ../drivers/hcsr04.c
    ../drivers/ina260.c
    ../drivers/mcp23017.c
    ../drivers/mpu6050.c
    ../drivers/sht4x.c
    ../rp2350/quadrature_encoder.c
    ../src/hbridge.c
)
pico_generate_pio_header(redbot_hardware_check
    "${CMAKE_CURRENT_LIST_DIR}/../rp2350/quadrature_encoder.pio"
)

target_include_directories(redbot_hardware_check PRIVATE
    ../include ../drivers ../rp2350
)
target_link_libraries(
    redbot_hardware_check
    PRIVATE pico_stdlib hardware_i2c hardware_pio hardware_pwm
)

pico_enable_stdio_usb(redbot_hardware_check 0)
pico_enable_stdio_uart(redbot_hardware_check 1)
pico_add_extra_outputs(redbot_hardware_check)
