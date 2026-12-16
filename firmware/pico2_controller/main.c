#include "FreeRTOS.h"
#include "queue.h"
#include "task.h"
#include "hardware/i2c.h"
#include "hardware/irq.h"
#include "hardware/pwm.h"
#include "hardware/uart.h"
#include "pico/stdlib.h"
#include "pico/rand.h"
#include "redbot/bench_protocol.h"
#include "redbot/hbridge.h"
#include "redbot/hcsr04.h"
#include "redbot/mpu6050.h"
#include "redbot/obstacle_guard.h"
#include "redbot/packet_protocol.h"
#include "redbot/watchdog.h"
#include "redbot_version.h"

#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>

#if defined(RASPBERRYPI_PICO2_W)
#define REDBOT_BOARD_ID REDBOT_BENCH_BOARD_PICO2_W
#elif defined(RASPBERRYPI_PICO2)
#define REDBOT_BOARD_ID REDBOT_BENCH_BOARD_PICO2
#else
#define REDBOT_BOARD_ID REDBOT_BENCH_BOARD_UNKNOWN
#endif

enum {
    HOST_TX = 8,
    HOST_RX = 9,
    DEBUG_TX = 16,
    DEBUG_RX = 17,
    BUTTON = 14,
    FRONT_BUMPER = 1,
    REAR_BUMPER = 15,
    RANGE_TRIGGER = 20,
    RANGE_ECHO = 21,
    IMU_SDA = 26,
    IMU_SCL = 27,
    IMU_ADDRESS = 0x68,
    IMU_I2C_TIMEOUT_US = 3000,
    IMU_REPORT_INTERVAL_MS = 5000,
    STATUS_REPORT_INTERVAL_MS = 1000,
    MOTOR_PWM_WRAP = 6249,
    MOTOR_WATCHDOG_MS = 800,
    OBSTACLE_SLOW_START_MM = 100,
    OBSTACLE_STOP_MM = 50,
    OBSTACLE_RESUME_MM = 75,
    OBSTACLE_MAX_RANGE_AGE_MS = 300,
    DEBUG_MESSAGE_SIZE = 128,
};

static const uint led_pins[] = {0, 2, 3, 4};
static const uint motor_enable_pins[] = {10, 11};
static const uint motor_direction_pins[] = {12, 13, 18, 19};
static QueueHandle_t uart_rx_queue;
static QueueHandle_t imu_report_queue;
static TaskHandle_t task_handles[REDBOT_BENCH_TASK_COUNT];
static volatile uint32_t task_seen_ms[REDBOT_BENCH_TASK_COUNT];
static volatile bool uart_rx_overflow;
static volatile bool echo_started;
static volatile bool echo_finished;
static volatile uint32_t echo_started_us;
static volatile uint32_t echo_finished_us;
static bool safety_changed;
static bool range_sampled;
static uint32_t range_sampled_at_ms;

typedef struct {
    bool raw;
    bool stable;
    uint32_t changed_at_ms;
} input_state_t;

typedef struct {
    bool valid;
    redbot_mpu6050_sample_t sample;
    char message[DEBUG_MESSAGE_SIZE];
} imu_report_t;

static redbot_bench_sensors_t sensors = {
    .motor_paused = true,
    .range_status = REDBOT_BENCH_RANGE_TIMEOUT,
};

static void fail(const char *message) {
    (void)save_and_disable_interrupts();
    uart_puts(uart0, message);
    uart_puts(uart0, "\r\n");
    for (;;) {
        tight_loop_contents();
    }
}

void redbot_freertos_assert_failed(void) {
    fail("FreeRTOS assertion failed");
}

void vApplicationMallocFailedHook(void) {
    fail("FreeRTOS allocation failed");
}

void vApplicationStackOverflowHook(TaskHandle_t task, char *name) {
    (void)task;
    (void)name;
    fail("FreeRTOS task stack overflow");
}

static void initialize_motor_outputs(void) {
    for (size_t i = 0;
         i < sizeof(motor_direction_pins) / sizeof(motor_direction_pins[0]);
         ++i) {
        gpio_init(motor_direction_pins[i]);
        gpio_put(motor_direction_pins[i], false);
        gpio_set_dir(motor_direction_pins[i], GPIO_OUT);
    }
    for (size_t i = 0;
         i < sizeof(motor_enable_pins) / sizeof(motor_enable_pins[0]); ++i) {
        gpio_init(motor_enable_pins[i]);
        gpio_put(motor_enable_pins[i], false);
        gpio_set_dir(motor_enable_pins[i], GPIO_OUT);
    }

    pwm_config motor_config = pwm_get_default_config();
    pwm_config_set_wrap(&motor_config, MOTOR_PWM_WRAP);
    pwm_config_set_clkdiv(&motor_config, 1.0f);
    const uint motor_slice = pwm_gpio_to_slice_num(motor_enable_pins[0]);
    pwm_init(motor_slice, &motor_config, false);
    for (size_t i = 0;
         i < sizeof(motor_enable_pins) / sizeof(motor_enable_pins[0]); ++i) {
        gpio_set_function(motor_enable_pins[i], GPIO_FUNC_PWM);
        pwm_set_gpio_level(motor_enable_pins[i], 0);
    }
    pwm_set_enabled(motor_slice, true);
}

static void initialize_outputs(void) {
    initialize_motor_outputs();
    bool initialized[NUM_PWM_SLICES] = {false};
    for (size_t i = 0; i < sizeof(led_pins) / sizeof(led_pins[0]); ++i) {
        const uint gpio = led_pins[i];
        const uint slice = pwm_gpio_to_slice_num(gpio);
        if (!initialized[slice]) {
            pwm_config config = pwm_get_default_config();
            pwm_config_set_wrap(&config, 255);
            pwm_config_set_clkdiv(&config, 125.0f);
            pwm_init(slice, &config, false);
            initialized[slice] = true;
        }
        gpio_set_function(gpio, GPIO_FUNC_PWM);
        pwm_set_gpio_level(gpio, 0);
    }
    for (uint slice = 0; slice < NUM_PWM_SLICES; ++slice) {
        if (initialized[slice]) {
            pwm_set_enabled(slice, true);
        }
    }
}

static void set_motor_paused(bool paused) {
    taskENTER_CRITICAL();
    sensors.motor_paused = paused;
    taskEXIT_CRITICAL();
}

static void stop_motor_outputs(void) {
    for (size_t i = 0;
         i < sizeof(motor_enable_pins) / sizeof(motor_enable_pins[0]); ++i) {
        pwm_set_gpio_level(motor_enable_pins[i], 0);
    }
    for (size_t i = 0;
         i < sizeof(motor_direction_pins) / sizeof(motor_direction_pins[0]);
         ++i) {
        gpio_put(motor_direction_pins[i], false);
    }
    set_motor_paused(true);
}

static void set_motor_channel(
    uint enable_pin,
    uint input_a_pin,
    uint input_b_pin,
    const redbot_hbridge_output_t *output
) {
    pwm_set_gpio_level(enable_pin, 0);
    gpio_put(input_a_pin, output->input_a);
    gpio_put(input_b_pin, output->input_b);
    const uint16_t level = (uint16_t)(
        output->pwm_duty * (float)MOTOR_PWM_WRAP + 0.5f
    );
    pwm_set_gpio_level(enable_pin, level);
}

static bool apply_wheel_targets(float left_rad_s, float right_rad_s) {
    float left_command;
    float right_command;
    redbot_hbridge_output_t left_output;
    redbot_hbridge_output_t right_output;
    if (!redbot_hbridge_normalize_wheel_target(
            left_rad_s, 5.0f, &left_command) ||
        !redbot_hbridge_normalize_wheel_target(
            right_rad_s, 5.0f, &right_command) ||
        !redbot_hbridge_map_command(left_command, &left_output) ||
        !redbot_hbridge_map_command(right_command, &right_output)) {
        return false;
    }

    set_motor_channel(
        motor_enable_pins[0], motor_direction_pins[0],
        motor_direction_pins[1], &left_output
    );
    set_motor_channel(
        motor_enable_pins[1], motor_direction_pins[2],
        motor_direction_pins[3], &right_output
    );
    set_motor_paused(
        left_output.pwm_duty == 0.0f && right_output.pwm_duty == 0.0f
    );
    return true;
}

static bool apply_guarded_wheel_targets(
    redbot_obstacle_guard_t *guard,
    float requested_left_rad_s,
    float requested_right_rad_s,
    bool *outputs_stopped
) {
    const uint32_t now_ms = to_ms_since_boot(get_absolute_time());
    bool range_valid;
    uint16_t range_mm;
    uint32_t range_age_ms;
    taskENTER_CRITICAL();
    range_valid = range_sampled &&
        sensors.range_status == REDBOT_BENCH_RANGE_OK;
    range_mm = sensors.range_mm;
    range_age_ms = range_sampled
        ? now_ms - range_sampled_at_ms
        : UINT32_MAX;
    taskEXIT_CRITICAL();

    float safe_left_rad_s;
    float safe_right_rad_s;
    if (!redbot_obstacle_guard_apply(
            guard,
            requested_left_rad_s,
            requested_right_rad_s,
            range_valid,
            range_mm,
            range_age_ms,
            &safe_left_rad_s,
            &safe_right_rad_s) ||
        !apply_wheel_targets(safe_left_rad_s, safe_right_rad_s)) {
        return false;
    }
    *outputs_stopped =
        safe_left_rad_s == 0.0f && safe_right_rad_s == 0.0f;
    return true;
}

static void uart_rx_irq(void) {
    BaseType_t task_woken = pdFALSE;
    while (uart_is_readable(uart1)) {
        const uint8_t value = (uint8_t)uart_getc(uart1);
        if (xQueueSendFromISR(uart_rx_queue, &value, &task_woken) != pdTRUE) {
            uart_rx_overflow = true;
        }
    }
    portYIELD_FROM_ISR(task_woken);
}

static void send_packet(const redbot_packet_t *packet) {
    uint8_t frame[REDBOT_PACKET_MAX_FRAME_SIZE];
    size_t length = 0;
    if (!redbot_packet_encode(packet, frame, sizeof(frame), &length)) {
        fail("Could not encode telemetry");
    }
    uart_write_blocking(uart1, frame, length);
}

static void send_telemetry(uint8_t *sequence) {
    redbot_bench_sensors_t snapshot;
    taskENTER_CRITICAL();
    snapshot = sensors;
    taskEXIT_CRITICAL();

    redbot_packet_t packet;
    if (!redbot_bench_safety_packet(&snapshot, *sequence, &packet)) {
        fail("Could not build safety telemetry");
    }
    send_packet(&packet);
    ++*sequence;
    if (!redbot_bench_range_packet(&snapshot, *sequence, &packet)) {
        fail("Could not build range telemetry");
    }
    send_packet(&packet);
    ++*sequence;
}

static void send_snapshot(uint64_t boot_id, uint32_t index) {
    redbot_bench_sensors_t snapshot;
    uint32_t timestamp_ms;
    uint32_t range_age_ms;
    taskENTER_CRITICAL();
    snapshot = sensors;
    timestamp_ms = to_ms_since_boot(get_absolute_time());
    range_age_ms = range_sampled ? timestamp_ms - range_sampled_at_ms : UINT32_MAX;
    taskEXIT_CRITICAL();

    redbot_packet_t packet;
    if (!redbot_bench_snapshot_packet(
            &snapshot, timestamp_ms, range_age_ms, boot_id, index, &packet)) {
        fail("Could not build snapshot telemetry");
    }
    send_packet(&packet);
}

static void check_in(size_t task) {
    task_seen_ms[task] = to_ms_since_boot(get_absolute_time());
}

static uint16_t saturate_u16(uint32_t value) {
    return value > UINT16_MAX ? UINT16_MAX : (uint16_t)value;
}

static void send_status(redbot_bench_health_t *health, uint8_t *sequence) {
    redbot_packet_t packet;
    if (!redbot_bench_info_packet(
            REDBOT_BOARD_ID, REDBOT_FIRMWARE_VERSION, *sequence, &packet)) {
        fail("Could not build info telemetry");
    }
    send_packet(&packet);
    ++*sequence;

    const uint32_t now_ms = to_ms_since_boot(get_absolute_time());
    health->uptime_ms = now_ms;
    health->free_heap_bytes = (uint32_t)xPortGetFreeHeapSize();
    health->min_free_heap_bytes = (uint32_t)xPortGetMinimumEverFreeHeapSize();
    for (size_t i = 0; i < REDBOT_BENCH_TASK_COUNT; ++i) {
        health->stack_free_words[i] = saturate_u16(
            (uint32_t)uxTaskGetStackHighWaterMark(task_handles[i])
        );
        health->task_age_ms[i] = saturate_u16(now_ms - task_seen_ms[i]);
    }
    if (!redbot_bench_health_packet(health, *sequence, &packet)) {
        fail("Could not build health telemetry");
    }
    send_packet(&packet);
    ++*sequence;
}

static void uart_task(void *argument) {
    (void)argument;
    redbot_bench_receiver_t receiver = {0};
    redbot_bench_health_t health = {0};
    redbot_watchdog_t motor_watchdog;
    if (!redbot_watchdog_init(&motor_watchdog, MOTOR_WATCHDOG_MS)) {
        fail("Could not initialize motor watchdog");
    }
    redbot_obstacle_guard_t obstacle_guard;
    if (!redbot_obstacle_guard_init(
            &obstacle_guard,
            OBSTACLE_SLOW_START_MM,
            OBSTACLE_STOP_MM,
            OBSTACLE_RESUME_MM,
            OBSTACLE_MAX_RANGE_AGE_MS)) {
        fail("Could not initialize obstacle guard");
    }
    bool motor_outputs_stopped = true;
    bool motor_command_active = false;
    bool motor_target_changed = false;
    float requested_left_rad_s = 0.0f;
    float requested_right_rad_s = 0.0f;
    bool led_host_control = false;
    uint8_t sequence = 0;
    char imu_debug_message[DEBUG_MESSAGE_SIZE + 2U] = {0};
    size_t imu_debug_length = 0;
    size_t imu_debug_offset = 0;
    TickType_t last_telemetry = xTaskGetTickCount();
    TickType_t last_motor_update = last_telemetry;
    TickType_t last_snapshot = last_telemetry;
    TickType_t last_status = last_telemetry;
    uint32_t snapshot_index = 0;
    const uint64_t boot_id = get_rand_64();
    TickType_t last_demo = last_telemetry;
    size_t demo_step = 0;
    static const uint8_t demo_levels[][4] = {
        {0, 0, 0, 0},
        {255, 0, 0, 0},
        {0, 255, 0, 0},
        {0, 0, 255, 0},
        {0, 0, 0, 255},
        {140, 0, 140, 0},
        {0, 140, 0, 140},
        {0, 0, 0, 0},
    };

    irq_set_exclusive_handler(UART1_IRQ, uart_rx_irq);
    irq_set_priority(UART1_IRQ, PICO_DEFAULT_IRQ_PRIORITY);
    irq_set_enabled(UART1_IRQ, true);
    uart_set_irq_enables(uart1, true, false);

    for (;;) {
        check_in(REDBOT_BENCH_TASK_UART);
        imu_report_t imu_report;
        if (imu_debug_offset >= imu_debug_length &&
            xQueueReceive(imu_report_queue, &imu_report, 0) == pdTRUE) {
            redbot_packet_t packet;
            if (!redbot_bench_imu_packet(
                    imu_report.valid ? &imu_report.sample : NULL,
                    sequence, &packet)) {
                fail("Could not build IMU telemetry");
            }
            send_packet(&packet);
            ++sequence;
            memcpy(imu_debug_message, imu_report.message, sizeof(imu_report.message));
            imu_debug_length = strlen(imu_debug_message);
            imu_debug_message[imu_debug_length++] = '\r';
            imu_debug_message[imu_debug_length++] = '\n';
            imu_debug_offset = 0;
        }
        for (size_t i = 0; i < 16U && imu_debug_offset < imu_debug_length &&
             uart_is_writable(uart0); ++i) {
            uart_putc_raw(uart0, imu_debug_message[imu_debug_offset++]);
        }
        if (uart_rx_overflow) {
            taskENTER_CRITICAL();
            uart_rx_overflow = false;
            xQueueReset(uart_rx_queue);
            taskEXIT_CRITICAL();
            if (!redbot_bench_receiver_discard(&receiver)) {
                fail("Could not reset UART receiver");
            }
            ++health.rx_overflows;
            uart_puts(uart0, "UART RX overflow; discarding through delimiter\r\n");
        }

        uint8_t value;
        size_t received = 0;
        while (received < 128U &&
               xQueueReceive(uart_rx_queue, &value, 0) == pdTRUE) {
            ++received;
            redbot_packet_t packet;
            uint8_t levels[4];
            const redbot_bench_rx_result_t result =
                redbot_bench_receiver_feed(&receiver, value, &packet);
            if (result == REDBOT_BENCH_RX_INVALID) {
                ++health.rx_invalid_frames;
                uart_puts(uart0, "Invalid or overlong UART packet\r\n");
            } else if (result == REDBOT_BENCH_RX_PACKET) {
                float left_rad_s;
                float right_rad_s;
                uint8_t control_mode;
                if (redbot_bench_read_wheel_targets(
                        &packet, &left_rad_s, &right_rad_s, &control_mode)) {
                    if (control_mode == REDBOT_BENCH_DRIVE_DISABLED) {
                        stop_motor_outputs();
                        motor_outputs_stopped = true;
                        motor_command_active = false;
                        motor_target_changed = false;
                        if (!redbot_watchdog_refresh(
                                &motor_watchdog,
                                to_ms_since_boot(get_absolute_time()))) {
                            fail("Could not refresh motor watchdog");
                        }
                    } else if (control_mode == REDBOT_BENCH_DRIVE_OPEN_LOOP) {
                        requested_left_rad_s = left_rad_s;
                        requested_right_rad_s = right_rad_s;
                        motor_command_active = true;
                        motor_target_changed = true;
                        if (!redbot_watchdog_refresh(
                                &motor_watchdog,
                                to_ms_since_boot(get_absolute_time()))) {
                            fail("Could not refresh motor watchdog");
                        }
                    } else {
                        ++health.rx_unsupported;
                        uart_puts(
                            uart0,
                            "Closed-loop motor command is not supported\r\n"
                        );
                    }
                } else if (redbot_bench_read_leds(&packet, levels)) {
                    for (size_t i = 0; i < 4U; ++i) {
                        pwm_set_gpio_level(led_pins[i], levels[i]);
                    }
                    led_host_control = true;
                } else {
                    ++health.rx_unsupported;
                    uart_puts(uart0, "Unsupported UART command\r\n");
                }
            }
        }
        const TickType_t now = xTaskGetTickCount();
        bool motor_expired;
        if (!redbot_watchdog_expired(
                &motor_watchdog, to_ms_since_boot(get_absolute_time()),
                &motor_expired)) {
            fail("Could not check motor watchdog");
        }
        if (motor_expired) {
            if (!motor_outputs_stopped) {
                stop_motor_outputs();
                motor_outputs_stopped = true;
            }
            motor_command_active = false;
            motor_target_changed = false;
        }
        if (motor_target_changed ||
            now - last_motor_update >= pdMS_TO_TICKS(10)) {
            const float control_left_rad_s = motor_command_active
                ? requested_left_rad_s
                : 0.0f;
            const float control_right_rad_s = motor_command_active
                ? requested_right_rad_s
                : 0.0f;
            if (!apply_guarded_wheel_targets(
                    &obstacle_guard,
                    control_left_rad_s,
                    control_right_rad_s,
                    &motor_outputs_stopped)) {
                fail("Could not apply guarded wheel targets");
            }
            last_motor_update = now;
            motor_target_changed = false;
        }
        const uint32_t demo_duration_ms =
            (demo_step == 0U || demo_step == 7U) ? 1000U : 1800U;
        if (!led_host_control &&
            now - last_demo >= pdMS_TO_TICKS(demo_duration_ms)) {
            demo_step = (demo_step + 1U) %
                (sizeof(demo_levels) / sizeof(demo_levels[0]));
            for (size_t i = 0; i < 4U; ++i) {
                pwm_set_gpio_level(led_pins[i], demo_levels[demo_step][i]);
            }
            last_demo = now;
        }
        taskENTER_CRITICAL();
        const bool changed = safety_changed;
        safety_changed = false;
        taskEXIT_CRITICAL();
        if (changed || now - last_telemetry >= pdMS_TO_TICKS(100)) {
            send_telemetry(&sequence);
            last_telemetry = now;
        }
        if (now - last_status >= pdMS_TO_TICKS(STATUS_REPORT_INTERVAL_MS)) {
            send_status(&health, &sequence);
            last_status = now;
        }
        const TickType_t elapsed = now - last_snapshot;
        const TickType_t snapshot_period = pdMS_TO_TICKS(20);
        if (elapsed >= snapshot_period) {
            const TickType_t slots = elapsed / snapshot_period;
            snapshot_index += (uint32_t)slots;
            last_snapshot += slots * snapshot_period;
            send_snapshot(boot_id, snapshot_index);
        }
        vTaskDelay(pdMS_TO_TICKS(1));
    }
}

static bool imu_read_registers(uint8_t reg, uint8_t *data, size_t length) {
    return i2c_write_timeout_us(
               i2c1, IMU_ADDRESS, &reg, 1, true, IMU_I2C_TIMEOUT_US
           ) == 1 &&
           i2c_read_timeout_us(
               i2c1, IMU_ADDRESS, data, length, false, IMU_I2C_TIMEOUT_US
           ) == (int)length;
}

static bool imu_write_register(uint8_t reg, uint8_t value) {
    const uint8_t data[] = {reg, value};
    return i2c_write_timeout_us(
        i2c1, IMU_ADDRESS, data, sizeof(data), false, IMU_I2C_TIMEOUT_US
    ) == (int)sizeof(data);
}

static void imu_task(void *argument) {
    (void)argument;
    const redbot_mpu6050_bus_t bus = {imu_read_registers, imu_write_register};
    i2c_init(i2c1, 100000);
    gpio_set_function(IMU_SDA, GPIO_FUNC_I2C);
    gpio_set_function(IMU_SCL, GPIO_FUNC_I2C);
    gpio_pull_up(IMU_SDA);
    gpio_pull_up(IMU_SCL);

    bool ready = false;
    TickType_t last_sample = xTaskGetTickCount();
    for (;;) {
        check_in(REDBOT_BENCH_TASK_IMU);
        vTaskDelayUntil(&last_sample, pdMS_TO_TICKS(IMU_REPORT_INTERVAL_MS));
        imu_report_t report = {0};
        if (!ready) {
            ready = redbot_mpu6050_initialize(&bus);
            if (ready) {
                vTaskDelay(pdMS_TO_TICKS(100));
            }
        }
        if (!ready) {
            snprintf(report.message, sizeof(report.message),
                     "MPU-6050 initialization failed; retrying in 5 seconds");
        } else {
            if (!redbot_mpu6050_read(&bus, &report.sample)) {
                ready = false;
                snprintf(report.message, sizeof(report.message),
                         "MPU-6050 read failed; retrying initialization");
            } else {
                report.valid = true;
                const int length = snprintf(
                    report.message, sizeof(report.message),
                    "MPU-6050 accel_raw=%d,%d,%d gyro_raw=%d,%d,%d",
                    (int)report.sample.accel[0], (int)report.sample.accel[1],
                    (int)report.sample.accel[2], (int)report.sample.gyro[0],
                    (int)report.sample.gyro[1], (int)report.sample.gyro[2]
                );
                if (length < 0 || (size_t)length >= sizeof(report.message)) {
                    snprintf(report.message, sizeof(report.message),
                             "Could not format MPU-6050 sample");
                }
            }
        }
        if (xQueueSend(imu_report_queue, &report, portMAX_DELAY) != pdTRUE) {
            fail("Could not queue MPU-6050 report");
        }
    }
}

static void setup_input(uint pin, bool active_low, input_state_t *input) {
    gpio_init(pin);
    gpio_set_dir(pin, GPIO_IN);
    if (active_low) {
        gpio_pull_up(pin);
    } else {
        gpio_pull_down(pin);
    }
    input->raw = gpio_get(pin) != active_low;
    input->stable = input->raw;
    input->changed_at_ms = to_ms_since_boot(get_absolute_time());
}

static bool update_input(uint pin, bool active_low, input_state_t *input,
                         uint32_t now_ms) {
    const bool raw = gpio_get(pin) != active_low;
    if (raw != input->raw) {
        input->raw = raw;
        input->changed_at_ms = now_ms;
    }
    if (input->stable != input->raw && now_ms - input->changed_at_ms >= 30U) {
        input->stable = input->raw;
        return true;
    }
    return false;
}

static void input_task(void *argument) {
    (void)argument;
    input_state_t button, front, rear;
    setup_input(BUTTON, false, &button);
    setup_input(FRONT_BUMPER, true, &front);
    setup_input(REAR_BUMPER, true, &rear);
    for (;;) {
        check_in(REDBOT_BENCH_TASK_INPUTS);
        const uint32_t now_ms = to_ms_since_boot(get_absolute_time());
        const bool button_changed = update_input(BUTTON, false, &button, now_ms);
        const bool front_changed = update_input(FRONT_BUMPER, true, &front, now_ms);
        const bool rear_changed = update_input(REAR_BUMPER, true, &rear, now_ms);
        taskENTER_CRITICAL();
        sensors.button = button.stable;
        sensors.front = front.stable;
        sensors.rear = rear.stable;
        if (button_changed && button.stable) {
            ++sensors.button_count;
        }
        if (button_changed || front_changed || rear_changed) {
            safety_changed = true;
        }
        taskEXIT_CRITICAL();
        vTaskDelay(pdMS_TO_TICKS(10));
    }
}

static void range_echo_irq(uint gpio, uint32_t events) {
    if (gpio != RANGE_ECHO) {
        return;
    }
    if ((events & GPIO_IRQ_EDGE_RISE) != 0U && !echo_started) {
        echo_started_us = time_us_32();
        echo_started = true;
    }
    if ((events & GPIO_IRQ_EDGE_FALL) != 0U && echo_started &&
        !echo_finished) {
        echo_finished_us = time_us_32();
        echo_finished = true;
    }
}

static void range_task(void *argument) {
    (void)argument;
    gpio_init(RANGE_TRIGGER);
    gpio_put(RANGE_TRIGGER, false);
    gpio_set_dir(RANGE_TRIGGER, GPIO_OUT);
    gpio_init(RANGE_ECHO);
    gpio_set_dir(RANGE_ECHO, GPIO_IN);
    gpio_pull_down(RANGE_ECHO);
    gpio_set_irq_callback(range_echo_irq);
    irq_set_enabled(IO_IRQ_BANK0, true);
    TickType_t next_sample = xTaskGetTickCount();

    for (;;) {
        check_in(REDBOT_BENCH_TASK_RANGE);
        taskENTER_CRITICAL();
        echo_started = false;
        echo_finished = false;
        gpio_acknowledge_irq(RANGE_ECHO, GPIO_IRQ_EDGE_RISE | GPIO_IRQ_EDGE_FALL);
        gpio_set_irq_enabled(
            RANGE_ECHO, GPIO_IRQ_EDGE_RISE | GPIO_IRQ_EDGE_FALL, true
        );
        taskEXIT_CRITICAL();

        const uint32_t trigger_at = time_us_32();
        gpio_put(RANGE_TRIGGER, true);
        busy_wait_us_32(10);
        gpio_put(RANGE_TRIGGER, false);
        while (!echo_finished && time_us_32() - trigger_at < 30000U) {
            vTaskDelay(pdMS_TO_TICKS(1));
        }

        taskENTER_CRITICAL();
        gpio_set_irq_enabled(
            RANGE_ECHO, GPIO_IRQ_EDGE_RISE | GPIO_IRQ_EDGE_FALL, false
        );
        const bool finished =
            echo_finished && echo_finished_us - trigger_at <= 30000U;
        const uint32_t pulse_us = echo_finished_us - echo_started_us;
        taskEXIT_CRITICAL();
        uint8_t status = REDBOT_BENCH_RANGE_TIMEOUT;
        uint32_t distance = 0;
        if (finished) {
            status = redbot_hcsr04_pulse_to_distance_mm(
                pulse_us, &distance
            ) ? REDBOT_BENCH_RANGE_OK : REDBOT_BENCH_RANGE_OUT_OF_RANGE;
        }
        taskENTER_CRITICAL();
        sensors.range_status = status;
        sensors.range_mm = (uint16_t)distance;
        range_sampled_at_ms = to_ms_since_boot(get_absolute_time());
        range_sampled = true;
        taskEXIT_CRITICAL();
        vTaskDelayUntil(&next_sample, pdMS_TO_TICKS(100));
    }
}

int main(void) {
    initialize_outputs();
    gpio_set_function(DEBUG_TX, UART_FUNCSEL_NUM(uart0, DEBUG_TX));
    gpio_set_function(DEBUG_RX, UART_FUNCSEL_NUM(uart0, DEBUG_RX));
    uart_init(uart0, 115200);
    uart_puts(uart0, "RedBot static FreeRTOS controller " REDBOT_FIRMWARE_VERSION
                     "; motor outputs default disabled\r\n");
    gpio_set_function(HOST_TX, UART_FUNCSEL_NUM(uart1, HOST_TX));
    gpio_set_function(HOST_RX, UART_FUNCSEL_NUM(uart1, HOST_RX));
    uart_init(uart1, 460800);
    uart_set_format(uart1, 8, 1, UART_PARITY_NONE);
    uart_rx_queue = xQueueCreate(256, sizeof(uint8_t));
    imu_report_queue = xQueueCreate(1, sizeof(imu_report_t));
    if (uart_rx_queue == NULL || imu_report_queue == NULL ||
        xTaskCreate(uart_task, "uart", 512, NULL, 3,
                    &task_handles[REDBOT_BENCH_TASK_UART]) != pdPASS ||
        xTaskCreate(input_task, "inputs", 256, NULL, 2,
                    &task_handles[REDBOT_BENCH_TASK_INPUTS]) != pdPASS ||
        xTaskCreate(range_task, "range", 256, NULL, 1,
                    &task_handles[REDBOT_BENCH_TASK_RANGE]) != pdPASS ||
        xTaskCreate(imu_task, "imu", 512, NULL, 1,
                    &task_handles[REDBOT_BENCH_TASK_IMU]) != pdPASS) {
        fail("Could not create controller tasks");
    }
    vTaskStartScheduler();
    fail("FreeRTOS scheduler stopped");
    return 1;
}
