cmake_minimum_required(VERSION 3.16)

option(PICO_NO_PICOTOOL "Skip the SDK's host-side picotool build" ON)

set(PICO_BOARD pico2_w CACHE STRING "Pico board")
include(pico_sdk_import.cmake)

project(redbot_pico2w_led_test C CXX ASM)

pico_sdk_init()

add_executable(redbot_pico2w_led_test
    main.c
    ../src/hbridge.c
    ../src/watchdog.c
    ../src/wheel_target_protocol.c
)

target_include_directories(redbot_pico2w_led_test PRIVATE ../include)
target_link_libraries(
    redbot_pico2w_led_test
    PRIVATE pico_stdlib hardware_pwm hardware_uart
)

pico_enable_stdio_usb(redbot_pico2w_led_test 0)
pico_enable_stdio_uart(redbot_pico2w_led_test 0)
pico_add_extra_outputs(redbot_pico2w_led_test)
