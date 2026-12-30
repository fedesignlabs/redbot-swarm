#include "FreeRTOS.h"
#include "queue.h"
#include "task.h"
#include "hardware/i2c.h"
#include "hardware/irq.h"
#include "hardware/pwm.h"
#include "hardware/uart.h"
#include "hardware/watchdog.h"
#include "hcsr04.h"
#include "ina260.h"
#include "mcp23017.h"
#include "mpu6050.h"
#include "pico/stdlib.h"
#include "pico/rand.h"
#include "quadrature_encoder.h"
#include "redbot/bench_protocol.h"
#include "redbot/board_pins.h"
#include "redbot/drop_off_guard.h"
#include "redbot/hbridge.h"
#include "redbot/obstacle_guard.h"
#include "redbot/packet_protocol.h"
#include "redbot/watchdog.h"
#include "redbot_version.h"
#include "sht4x.h"

#include <stdbool.h>
#include <stdarg.h>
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
    HOST_TX = REDBOT_PIN_HOST_TX,
    HOST_RX = REDBOT_PIN_HOST_RX,
    DEBUG_TX = REDBOT_PIN_DEBUG_TX,
    DEBUG_RX = REDBOT_PIN_DEBUG_RX,
    BUTTON = REDBOT_PIN_BUTTON,
    FRONT_BUMPER = REDBOT_PIN_FRONT_BUMPER,
    REAR_BUMPER = REDBOT_PIN_REAR_BUMPER,
    RANGE_TRIGGER = REDBOT_PIN_RANGE_TRIGGER,
    RANGE_ECHO = REDBOT_PIN_RANGE_ECHO,
    IMU_SDA = REDBOT_PIN_IMU_SDA,
    IMU_SCL = REDBOT_PIN_IMU_SCL,
    IMU_ADDRESS = 0x68,
    SHT41_ADDRESS = 0x44,
    INA260_ADDRESS = 0x40,
    MCP23017_ADDRESS = 0x20,
    IMU_I2C_TIMEOUT_US = 3000,
    DROP_OFF_MAX_SAMPLE_AGE_MS = 500,
    DROP_OFF_CLEAR_MS = 250,
    POWER_REPORT_INTERVAL_MS = 200,
    IMU_REPORT_INTERVAL_MS = 5000,
    STATUS_REPORT_INTERVAL_MS = 1000,
    MOTOR_PWM_WRAP = 6249,
    MOTOR_WATCHDOG_MS = 800,
    HARDWARE_WATCHDOG_MS = 500,
    OBSTACLE_SLOW_START_MM = 100,
    OBSTACLE_STOP_MM = 50,
    OBSTACLE_RESUME_MM = 75,
    OBSTACLE_MAX_RANGE_AGE_MS = 300,
    DEBUG_MESSAGE_SIZE = 128,
    DEBUG_QUEUE_LENGTH = 16,
};

static const uint led_pins[] = {
    REDBOT_PIN_LED_LEFT_A, REDBOT_PIN_LED_LEFT_B,
    REDBOT_PIN_LED_RIGHT_A, REDBOT_PIN_LED_RIGHT_B,
};
static const uint motor_enable_pins[] = {
    REDBOT_PIN_MOTOR_LEFT_ENABLE, REDBOT_PIN_MOTOR_RIGHT_ENABLE,
};
static const uint motor_direction_pins[] = {
    REDBOT_PIN_MOTOR_LEFT_IN1, REDBOT_PIN_MOTOR_LEFT_IN2,
    REDBOT_PIN_MOTOR_RIGHT_IN3, REDBOT_PIN_MOTOR_RIGHT_IN4,
};
static quadrature_encoder_t left_encoder;
static quadrature_encoder_t right_encoder;
static QueueHandle_t uart_rx_queue;
static QueueHandle_t imu_report_queue;
static QueueHandle_t environment_report_queue;
static QueueHandle_t power_report_queue;
static QueueHandle_t debug_queue;
static uint32_t debug_dropped;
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
static bool drop_off_sampled;
static uint32_t drop_off_sampled_at_ms;

typedef struct {
    bool raw;
    bool stable;
    uint32_t changed_at_ms;
} input_state_t;

typedef struct {
    bool valid;
    bool initialization_failed;
    mpu6050_sample_t sample;
} imu_report_t;

typedef struct {
    bool valid;
    sht4x_sample_t sample;
} environment_report_t;

typedef struct {
    bool valid;
    ina260_sample_t sample;
} power_report_t;

typedef struct {
    float left_rad_s;
    float right_rad_s;
    uint8_t range_status;
    uint16_t range_mm;
    uint32_t range_age_ms;
    bool range_sampled;
    uint8_t drop_off_status;
    uint8_t drop_off_mask;
    uint32_t drop_off_age_ms;
    bool drop_off_sampled;
} guarded_targets_t;

static redbot_bench_sensors_t sensors = {
    .motor_paused = true,
    .range_status = REDBOT_BENCH_RANGE_TIMEOUT,
    .drop_off_status = REDBOT_BENCH_DROP_OFF_ERROR,
};

static void debug_log(const char *format, ...) {
    static char message[DEBUG_MESSAGE_SIZE];
    va_list arguments;
    va_start(arguments, format);
    const int length = vsnprintf(message, sizeof(message) - 2U, format, arguments);
    va_end(arguments);
    if (length < 0 || (size_t)length >= sizeof(message) - 2U) {
        ++debug_dropped;
        return;
    }
    message[length] = '\r';
    message[length + 1] = '\n';
    message[length + 2] = '\0';
    if (xQueueSend(debug_queue, message, 0) != pdTRUE) {
        ++debug_dropped;
    }
}

static void debug_drain(void) {
    static char message[DEBUG_MESSAGE_SIZE];
    static size_t offset;
    static size_t length;
    if (offset >= length &&
        xQueueReceive(debug_queue, message, 0) == pdTRUE) {
        offset = 0;
        length = strlen(message);
    }
    for (size_t i = 0; i < 32U && offset < length &&
         uart_is_writable(uart0); ++i) {
        uart_putc_raw(uart0, message[offset++]);
    }
    if (debug_dropped > 0U && uxQueueSpacesAvailable(debug_queue) > 0U) {
        const uint32_t dropped = debug_dropped;
        debug_dropped = 0U;
        debug_log("Debug: %lu messages dropped", (unsigned long)dropped);
    }
}

// Avoids FreeRTOS calls because the kernel may be the thing that failed.
static void force_motor_pins_low(void) {
    for (size_t i = 0;
         i < sizeof(motor_enable_pins) / sizeof(motor_enable_pins[0]); ++i) {
        gpio_put(motor_enable_pins[i], false);
        gpio_set_dir(motor_enable_pins[i], GPIO_OUT);
        gpio_set_function(motor_enable_pins[i], GPIO_FUNC_SIO);
    }
    for (size_t i = 0;
         i < sizeof(motor_direction_pins) / sizeof(motor_direction_pins[0]);
         ++i) {
        gpio_put(motor_direction_pins[i], false);
    }
}

static void fail(const char *message) {
    (void)save_and_disable_interrupts();
    force_motor_pins_low();
    watchdog_disable();
    uart_puts(uart0, "FATAL: ");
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
    redbot_drop_off_guard_t *drop_off_guard,
    float requested_left_rad_s,
    float requested_right_rad_s,
    guarded_targets_t *targets
) {
    const uint32_t now_ms = to_ms_since_boot(get_absolute_time());
    taskENTER_CRITICAL();
    targets->range_sampled = range_sampled;
    targets->range_status = sensors.range_status;
    targets->range_mm = sensors.range_mm;
    targets->range_age_ms = range_sampled
        ? now_ms - range_sampled_at_ms
        : UINT32_MAX;
    targets->drop_off_sampled = drop_off_sampled;
    targets->drop_off_status = sensors.drop_off_status;
    targets->drop_off_mask = sensors.drop_off_mask;
    targets->drop_off_age_ms = drop_off_sampled
        ? now_ms - drop_off_sampled_at_ms
        : UINT32_MAX;
    taskEXIT_CRITICAL();

    if (!redbot_obstacle_guard_apply(
            guard,
            requested_left_rad_s,
            requested_right_rad_s,
            targets->range_sampled &&
                targets->range_status == REDBOT_BENCH_RANGE_OK,
            targets->range_mm,
            targets->range_age_ms,
            &targets->left_rad_s,
            &targets->right_rad_s)) {
        return false;
    }
    const redbot_drop_off_sample_t drop_off_sample = {
        .valid = targets->drop_off_sampled &&
            targets->drop_off_status == REDBOT_BENCH_DROP_OFF_OK,
        .drop_mask = targets->drop_off_mask,
        .sample_age_ms = targets->drop_off_age_ms,
    };
    if (!redbot_drop_off_guard_apply(
            drop_off_guard,
            targets->left_rad_s,
            targets->right_rad_s,
            &drop_off_sample,
            now_ms,
            &targets->left_rad_s,
            &targets->right_rad_s) ||
        !apply_wheel_targets(targets->left_rad_s, targets->right_rad_s)) {
        return false;
    }
    return true;
}

static const char *range_status_name(uint8_t status) {
    switch (status) {
        case REDBOT_BENCH_RANGE_OK: return "ok";
        case REDBOT_BENCH_RANGE_TIMEOUT: return "timeout";
        case REDBOT_BENCH_RANGE_OUT_OF_RANGE: return "out_of_range";
        default: return "unknown";
    }
}

static const char *drop_off_status_name(uint8_t status) {
    switch (status) {
        case REDBOT_BENCH_DROP_OFF_OK: return "ok";
        case REDBOT_BENCH_DROP_OFF_ERROR: return "error";
        default: return "unknown";
    }
}

static int motor_duty_tenths_percent(float target_rad_s) {
    if (target_rad_s > 5.0f) {
        target_rad_s = 5.0f;
    } else if (target_rad_s < -5.0f) {
        target_rad_s = -5.0f;
    }
    const float duty = target_rad_s * 200.0f;
    return (int)(duty < 0.0f ? duty - 0.5f : duty + 0.5f);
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
    if (!redbot_bench_drop_off_packet(&snapshot, *sequence, &packet)) {
        fail("Could not build drop-off telemetry");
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

static void send_odometry(uint8_t *sequence) {
    redbot_packet_t packet;
    redbot_bench_odometry_t sample;
    sample.sampled_at_us = time_us_32();
    sample.left_count = quadrature_encoder_read(&left_encoder);
    sample.right_count = quadrature_encoder_read(&right_encoder);
    if (!redbot_bench_odom_packet(&sample, *sequence, &packet)) {
        fail("Could not build odometry telemetry");
    }
    send_packet(&packet);
    ++*sequence;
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
    redbot_drop_off_guard_t drop_off_guard;
    if (!redbot_drop_off_guard_init(
            &drop_off_guard,
            DROP_OFF_MAX_SAMPLE_AGE_MS,
            DROP_OFF_CLEAR_MS)) {
        fail("Could not initialize drop-off guard");
    }
    bool motor_outputs_stopped = true;
    bool motor_command_active = false;
    bool motor_target_changed = false;
    bool motor_diagnostic_pending = false;
    float requested_left_rad_s = 0.0f;
    float requested_right_rad_s = 0.0f;
    bool led_host_control = false;
    uint8_t last_led_levels[4] = {0};
    uint8_t sequence = 0;
    int imu_status = -1;
    int environment_status = -1;
    int power_status = -1;
    int last_range_status = -1;
    int last_guard_status = -1;
    int last_left_duty = 0;
    int last_right_duty = 0;
    int last_drop_off_status = -1;
    int last_drop_off_mask = -1;
    redbot_bench_sensors_t previous_inputs = {0};
    bool inputs_reported = false;
    TickType_t last_telemetry = xTaskGetTickCount();
    TickType_t last_motor_update = last_telemetry;
    TickType_t last_motor_diagnostic = last_telemetry;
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
    watchdog_enable(HARDWARE_WATCHDOG_MS, true);

    for (;;) {
        watchdog_update();
        check_in(REDBOT_BENCH_TASK_UART);
#ifdef REDBOT_STALL_TEST
        taskENTER_CRITICAL();
        const bool stall = sensors.button;
        taskEXIT_CRITICAL();
        while (stall) {
            tight_loop_contents();
        }
#endif
        imu_report_t imu_report;
        if (xQueueReceive(imu_report_queue, &imu_report, 0) == pdTRUE) {
            redbot_packet_t packet;
            if (!redbot_bench_imu_packet(
                    imu_report.valid ? &imu_report.sample : NULL,
                    sequence, &packet)) {
                fail("Could not build IMU telemetry");
            }
            send_packet(&packet);
            ++sequence;
            const int new_status = imu_report.valid
                ? 0 : imu_report.initialization_failed ? 1 : 2;
            if (new_status != imu_status) {
                if (new_status == 0) {
                    debug_log("IMU: ready");
                } else if (new_status == 1) {
                    debug_log("ERROR: MPU-6050 initialization failed; retrying");
                } else {
                    debug_log("ERROR: MPU-6050 read failed; retrying");
                }
                imu_status = new_status;
            }
        }
        environment_report_t environment_report;
        if (xQueueReceive(environment_report_queue, &environment_report, 0) == pdTRUE) {
            redbot_packet_t packet;
            if (!redbot_bench_environment_packet(
                    environment_report.valid ? &environment_report.sample : NULL,
                    sequence, &packet)) {
                fail("Could not build environment telemetry");
            }
            send_packet(&packet);
            ++sequence;
            const int new_status = environment_report.valid ? 0 : 1;
            if (new_status != environment_status) {
                debug_log(new_status == 0
                    ? "SHT41: ready" : "ERROR: SHT41 read failed; retrying");
                environment_status = new_status;
            }
        }
        power_report_t power_report;
        if (xQueueReceive(power_report_queue, &power_report, 0) == pdTRUE) {
            redbot_packet_t packet;
            if (!redbot_bench_power_packet(
                    power_report.valid ? &power_report.sample : NULL,
                    sequence, &packet)) {
                fail("Could not build power telemetry");
            }
            send_packet(&packet);
            ++sequence;
            const int new_status = power_report.valid ? 0 : 1;
            if (new_status != power_status) {
                debug_log(new_status == 0
                    ? "INA260: ready" : "ERROR: INA260 read failed; retrying");
                power_status = new_status;
            }
        }
        debug_drain();
        if (uart_rx_overflow) {
            taskENTER_CRITICAL();
            uart_rx_overflow = false;
            xQueueReset(uart_rx_queue);
            taskEXIT_CRITICAL();
            if (!redbot_bench_receiver_discard(&receiver)) {
                fail("Could not reset UART receiver");
            }
            ++health.rx_overflows;
            debug_log("ERROR: UART RX overflow; discarding through delimiter");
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
                debug_log("ERROR: invalid or overlong UART packet");
            } else if (result == REDBOT_BENCH_RX_PACKET) {
                float left_rad_s;
                float right_rad_s;
                uint8_t control_mode;
                if (redbot_bench_read_wheel_targets(
                        &packet, &left_rad_s, &right_rad_s, &control_mode)) {
                    if (control_mode == REDBOT_BENCH_DRIVE_DISABLED) {
                        if (motor_command_active || !motor_outputs_stopped) {
                            debug_log("CMD: motor outputs disabled");
                        }
                        stop_motor_outputs();
                        motor_outputs_stopped = true;
                        motor_command_active = false;
                        motor_target_changed = false;
                        motor_diagnostic_pending = false;
                        last_guard_status = -1;
                        if (!redbot_watchdog_refresh(
                                &motor_watchdog,
                                to_ms_since_boot(get_absolute_time()))) {
                            fail("Could not refresh motor watchdog");
                        }
                    } else if (control_mode == REDBOT_BENCH_DRIVE_OPEN_LOOP) {
                        if (!motor_command_active ||
                            left_rad_s != requested_left_rad_s ||
                            right_rad_s != requested_right_rad_s) {
                            debug_log(
                                "CMD: wheel targets left=%.2f right=%.2f rad/s",
                                (double)left_rad_s, (double)right_rad_s
                            );
                            motor_diagnostic_pending = true;
                        }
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
                        debug_log("ERROR: closed-loop motor command is unsupported");
                    }
                } else if (redbot_bench_read_leds(&packet, levels)) {
                    if (!led_host_control ||
                        memcmp(last_led_levels, levels, sizeof(levels)) != 0) {
                        debug_log(
                            "CMD: LED levels %u %u %u %u",
                            (unsigned)levels[0], (unsigned)levels[1],
                            (unsigned)levels[2], (unsigned)levels[3]
                        );
                        memcpy(last_led_levels, levels, sizeof(levels));
                    }
                    for (size_t i = 0; i < 4U; ++i) {
                        pwm_set_gpio_level(led_pins[i], levels[i]);
                    }
                    led_host_control = true;
                } else {
                    ++health.rx_unsupported;
                    debug_log("ERROR: unsupported or malformed UART command type=0x%02x",
                              (unsigned)packet.message_type);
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
            if (motor_command_active) {
                debug_log("Motor: command watchdog expired; outputs stopped");
            }
            if (!motor_outputs_stopped) {
                stop_motor_outputs();
                motor_outputs_stopped = true;
            }
            motor_command_active = false;
            motor_target_changed = false;
            motor_diagnostic_pending = false;
            last_guard_status = -1;
        }
        if (motor_target_changed ||
            now - last_motor_update >= pdMS_TO_TICKS(10)) {
            const float control_left_rad_s = motor_command_active
                ? requested_left_rad_s
                : 0.0f;
            const float control_right_rad_s = motor_command_active
                ? requested_right_rad_s
                : 0.0f;
            guarded_targets_t targets;
            if (!apply_guarded_wheel_targets(
                    &obstacle_guard,
                    &drop_off_guard,
                    control_left_rad_s,
                    control_right_rad_s,
                    &targets)) {
                fail("Could not apply guarded wheel targets");
            }
            motor_outputs_stopped =
                targets.left_rad_s == 0.0f && targets.right_rad_s == 0.0f;
            if (motor_command_active) {
                int guard_status = 0;
                if (control_left_rad_s > 0.0f || control_right_rad_s > 0.0f) {
                    if (redbot_drop_off_guard_blocked(&drop_off_guard)) {
                        guard_status = 4;
                    } else if (!targets.range_sampled ||
                        targets.range_status != REDBOT_BENCH_RANGE_OK ||
                        targets.range_age_ms > OBSTACLE_MAX_RANGE_AGE_MS) {
                        guard_status = 3;
                    } else if (obstacle_guard.stopped) {
                        guard_status = 2;
                    } else if (targets.left_rad_s != control_left_rad_s ||
                               targets.right_rad_s != control_right_rad_s) {
                        guard_status = 1;
                    }
                }
                const int left_duty = motor_duty_tenths_percent(targets.left_rad_s);
                const int right_duty = motor_duty_tenths_percent(targets.right_rad_s);
                if (motor_diagnostic_pending || guard_status != last_guard_status ||
                    ((left_duty != last_left_duty || right_duty != last_right_duty) &&
                     now - last_motor_diagnostic >= pdMS_TO_TICKS(1000))) {
                    static const char *const guard_names[] = {
                        "not limiting", "slowing", "obstacle", "range invalid/stale",
                        "drop-off blocked"
                    };
                    debug_log(
                        "Motor: applied left=%.2f right=%.2f rad/s; duty=%.1f%%/%.1f%%",
                        (double)targets.left_rad_s, (double)targets.right_rad_s,
                        (double)left_duty / 10.0, (double)right_duty / 10.0
                    );
                    debug_log(
                        "Guard: %s; range=%s %u mm age=%lu ms",
                        guard_names[guard_status],
                        targets.range_sampled
                            ? range_status_name(targets.range_status) : "not sampled",
                        (unsigned)targets.range_mm,
                        (unsigned long)targets.range_age_ms
                    );
                    last_guard_status = guard_status;
                    last_left_duty = left_duty;
                    last_right_duty = right_duty;
                    last_motor_diagnostic = now;
                    motor_diagnostic_pending = false;
                }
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
        const redbot_bench_sensors_t current_inputs = sensors;
        const bool current_range_sampled = range_sampled;
        const bool current_drop_off_sampled = drop_off_sampled;
        taskEXIT_CRITICAL();
        if (!inputs_reported || changed) {
            if (!inputs_reported || current_inputs.button != previous_inputs.button) {
                debug_log("Input: button %s",
                          current_inputs.button ? "pressed" : "released");
            }
            if (!inputs_reported || current_inputs.front != previous_inputs.front) {
                debug_log("Input: front bumper %s",
                          current_inputs.front ? "pressed" : "released");
            }
            if (!inputs_reported || current_inputs.rear != previous_inputs.rear) {
                debug_log("Input: rear bumper %s",
                          current_inputs.rear ? "pressed" : "released");
            }
            previous_inputs = current_inputs;
            inputs_reported = true;
        }
        if (current_range_sampled &&
            current_inputs.range_status != last_range_status) {
            debug_log("Range: %s%s",
                      range_status_name(current_inputs.range_status),
                      current_inputs.range_status == REDBOT_BENCH_RANGE_OK
                          ? "" : "; forward motion blocked");
            last_range_status = current_inputs.range_status;
        }
        if (current_drop_off_sampled &&
            (current_inputs.drop_off_status != last_drop_off_status ||
             current_inputs.drop_off_mask != last_drop_off_mask)) {
            debug_log("Drop-off: %s mask=0x%02x%s",
                      drop_off_status_name(current_inputs.drop_off_status),
                      (unsigned)current_inputs.drop_off_mask,
                      current_inputs.drop_off_status == REDBOT_BENCH_DROP_OFF_OK &&
                              current_inputs.drop_off_mask == 0U
                          ? "" : "; forward motion blocked");
            last_drop_off_status = current_inputs.drop_off_status;
            last_drop_off_mask = current_inputs.drop_off_mask;
        }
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
            send_odometry(&sequence);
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

static bool sht41_write(uint8_t command) {
    return i2c_write_timeout_us(
        i2c1, SHT41_ADDRESS, &command, 1, false, IMU_I2C_TIMEOUT_US
    ) == 1;
}

static bool sht41_read(uint8_t *data, size_t length) {
    return i2c_read_timeout_us(
        i2c1, SHT41_ADDRESS, data, length, false, IMU_I2C_TIMEOUT_US
    ) == (int)length;
}

static void sht41_delay_ms(uint32_t duration_ms) {
    vTaskDelay(pdMS_TO_TICKS(duration_ms));
}

static bool ina260_read_register(uint8_t reg, uint8_t *data, size_t length) {
    return i2c_write_timeout_us(
               i2c1, INA260_ADDRESS, &reg, 1, true, IMU_I2C_TIMEOUT_US
           ) == 1 &&
           i2c_read_timeout_us(
               i2c1, INA260_ADDRESS, data, length, false, IMU_I2C_TIMEOUT_US
           ) == (int)length;
}

static bool ina260_write_register(uint8_t reg, uint16_t value) {
    const uint8_t data[] = {reg, (uint8_t)(value >> 8), (uint8_t)value};
    return i2c_write_timeout_us(
        i2c1, INA260_ADDRESS, data, sizeof(data), false, IMU_I2C_TIMEOUT_US
    ) == (int)sizeof(data);
}

static bool mcp23017_read_register(uint8_t reg, uint8_t *value) {
    return i2c_write_timeout_us(
               i2c1, MCP23017_ADDRESS, &reg, 1, true, IMU_I2C_TIMEOUT_US
           ) == 1 &&
           i2c_read_timeout_us(
               i2c1, MCP23017_ADDRESS, value, 1, false, IMU_I2C_TIMEOUT_US
           ) == 1;
}

static bool mcp23017_write_register(uint8_t reg, uint8_t value) {
    const uint8_t data[] = {reg, value};
    return i2c_write_timeout_us(
        i2c1, MCP23017_ADDRESS, data, sizeof(data), false, IMU_I2C_TIMEOUT_US
    ) == (int)sizeof(data);
}

static void sample_drop_off(void) {
    static const mcp23017_bus_t bus = {
        mcp23017_read_register, mcp23017_write_register
    };
    static bool ready;
    if (!ready) {
        ready = mcp23017_initialize(&bus);
    }
    uint8_t drop_mask = 0U;
    uint8_t status = REDBOT_BENCH_DROP_OFF_ERROR;
    if (ready && mcp23017_read(&bus, &drop_mask)) {
        status = REDBOT_BENCH_DROP_OFF_OK;
    } else {
        ready = false;
        drop_mask = 0U;
    }
    taskENTER_CRITICAL();
    sensors.drop_off_status = status;
    sensors.drop_off_mask = drop_mask;
    drop_off_sampled_at_ms = to_ms_since_boot(get_absolute_time());
    drop_off_sampled = true;
    taskEXIT_CRITICAL();
}

static void report_power(void) {
    static const ina260_bus_t bus = {ina260_read_register, ina260_write_register};
    static bool ready;
    power_report_t report = {0};
    if (!ready) {
        ready = ina260_initialize(&bus);
        if (ready) {
            // The first average is not complete until the next interval.
            return;
        }
    } else {
        report.valid = ina260_read(&bus, &report.sample);
        ready = report.valid;
    }
    if (xQueueSend(power_report_queue, &report, portMAX_DELAY) != pdTRUE) {
        fail("Could not queue INA260 report");
    }
}

// Also reads the SHT41, INA260 and MCP23017 so that one task owns I2C1.
static void imu_task(void *argument) {
    (void)argument;
    const mpu6050_bus_t bus = {imu_read_registers, imu_write_register};
    const sht4x_bus_t sht41_bus = {sht41_write, sht41_read, sht41_delay_ms};
    i2c_init(i2c1, 100000);
    gpio_set_function(IMU_SDA, GPIO_FUNC_I2C);
    gpio_set_function(IMU_SCL, GPIO_FUNC_I2C);
    gpio_pull_up(IMU_SDA);
    gpio_pull_up(IMU_SCL);

    bool ready = false;
    uint32_t since_imu_report_ms = 0;
    TickType_t last_sample = xTaskGetTickCount();
    for (;;) {
        check_in(REDBOT_BENCH_TASK_IMU);
        vTaskDelayUntil(&last_sample, pdMS_TO_TICKS(POWER_REPORT_INTERVAL_MS));
        sample_drop_off();
        report_power();
        since_imu_report_ms += POWER_REPORT_INTERVAL_MS;
        if (since_imu_report_ms < IMU_REPORT_INTERVAL_MS) {
            continue;
        }
        since_imu_report_ms = 0;
        imu_report_t report = {0};
        if (!ready) {
            ready = mpu6050_initialize(&bus);
            if (ready) {
                vTaskDelay(pdMS_TO_TICKS(100));
            }
        }
        if (!ready) {
            report.initialization_failed = true;
        } else {
            if (!mpu6050_read(&bus, &report.sample)) {
                ready = false;
            } else {
                report.valid = true;
            }
        }
        if (xQueueSend(imu_report_queue, &report, portMAX_DELAY) != pdTRUE) {
            fail("Could not queue MPU-6050 report");
        }
        environment_report_t environment = {0};
        environment.valid = sht4x_read(&sht41_bus, &environment.sample);
        if (xQueueSend(environment_report_queue, &environment, portMAX_DELAY) != pdTRUE) {
            fail("Could not queue SHT41 report");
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
    setup_input(FRONT_BUMPER, false, &front);
    setup_input(REAR_BUMPER, false, &rear);
    for (;;) {
        check_in(REDBOT_BENCH_TASK_INPUTS);
        const uint32_t now_ms = to_ms_since_boot(get_absolute_time());
        const bool button_changed = update_input(BUTTON, false, &button, now_ms);
        const bool front_changed = update_input(FRONT_BUMPER, false, &front, now_ms);
        const bool rear_changed = update_input(REAR_BUMPER, false, &rear, now_ms);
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
            status = hcsr04_pulse_to_distance_mm(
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
#ifdef REDBOT_STALL_TEST
    uart_puts(uart0, "STALL TEST BUILD: a button press stalls the uart task\r\n");
#endif
    if (watchdog_enable_caused_reboot()) {
        // Clear the SDK's marker so the next manual reset boots normally.
        watchdog_hw->scratch[4] = 0;
        fail("hardware watchdog reset; reset the Pico to continue");
    }
    quadrature_encoder_init(&left_encoder, pio0,
                            REDBOT_PIN_ENCODER_LEFT_A, REDBOT_PIN_ENCODER_LEFT_B);
    quadrature_encoder_init(&right_encoder, pio1,
                            REDBOT_PIN_ENCODER_RIGHT_A, REDBOT_PIN_ENCODER_RIGHT_B);
    gpio_set_function(HOST_TX, UART_FUNCSEL_NUM(uart1, HOST_TX));
    gpio_set_function(HOST_RX, UART_FUNCSEL_NUM(uart1, HOST_RX));
    uart_init(uart1, 460800);
    uart_set_format(uart1, 8, 1, UART_PARITY_NONE);
    uart_rx_queue = xQueueCreate(256, sizeof(uint8_t));
    imu_report_queue = xQueueCreate(1, sizeof(imu_report_t));
    environment_report_queue = xQueueCreate(1, sizeof(environment_report_t));
    power_report_queue = xQueueCreate(1, sizeof(power_report_t));
    debug_queue = xQueueCreate(DEBUG_QUEUE_LENGTH, DEBUG_MESSAGE_SIZE);
    if (uart_rx_queue == NULL || imu_report_queue == NULL ||
        environment_report_queue == NULL || power_report_queue == NULL ||
        debug_queue == NULL ||
        xTaskCreate(uart_task, "uart", 768, NULL, 3,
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
