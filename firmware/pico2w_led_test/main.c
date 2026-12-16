#include "hardware/clocks.h"
#include "hardware/pwm.h"
#include "hardware/uart.h"
#include "pico/platform.h"
#include "pico/stdlib.h"
#include "redbot/hbridge.h"
#include "redbot/hcsr04.h"
#include "redbot/led_command_protocol.h"
#include "redbot/watchdog.h"
#include "redbot/wheel_target_protocol.h"

#include <stdbool.h>
#include <stddef.h>
#include <stdio.h>
#include <stdint.h>

enum {
    LEFT_A_GPIO = 0,
    FRONT_BUMPER_GPIO = 1,
    LEFT_B_GPIO = 2,
    RIGHT_A_GPIO = 3,
    RIGHT_B_GPIO = 4,
    L298N_ENA_GPIO = 10,
    L298N_IN1_GPIO = 12,
    L298N_IN2_GPIO = 13,
    BUTTON_GPIO = 14,
    L298N_ENB_GPIO = 11,
    L298N_IN3_GPIO = 18,
    L298N_IN4_GPIO = 19,
    REAR_BUMPER_GPIO = 15,
    RANGE_TRIGGER_GPIO = 20,
    RANGE_ECHO_GPIO = 21,
    HOST_UART_TX_GPIO = 8,
    HOST_UART_RX_GPIO = 9,
    HOST_UART_BAUD = 115200,
    DEBUG_UART_TX_GPIO = 16,
    DEBUG_UART_RX_GPIO = 17,
    DEBUG_UART_BAUD = 115200,
    LED_PWM_TOP = 255,
    MOTOR_PWM_FREQUENCY_HZ = 20000,
    MOTOR_DIRECTION_DEAD_TIME_US = 100,
    RANGE_SAMPLE_INTERVAL_MS = 100,
    RANGE_ECHO_TIMEOUT_US = 30000,
    BUTTON_DEBOUNCE_MS = 30,
    BUTTON_REPORT_INTERVAL_MS = 250,
    BUMPER_REPORT_INTERVAL_MS = 250,
    COMMAND_TIMEOUT_MS = 800,
    STEP_DURATION_MS = 1800, //1800
    IDLE_DURATION_MS = 1000, //1000
    LOOP_INTERVAL_MS = 10,
    HOST_UART_FRAME_CAPACITY = 64
};

#define LED_PWM_CLOCK_DIVIDER 125.0f
#define MOTOR_FULL_SCALE_RAD_S 5.0f
#define MOTOR_PWM_CLOCK_DIVIDER 1.0f

typedef struct {
    const char *name;
    redbot_led_levels_t levels;
    uint32_t duration_ms;
} led_test_step_t;

typedef struct {
    bool raw_pressed;
    bool stable_pressed;
    uint32_t raw_change_ms;
} debounced_input_state_t;

typedef struct {
    bool active;
    float left_rad_s;
    float right_rad_s;
} host_control_state_t;

typedef enum {
    RANGE_MEASUREMENT_OK,
    RANGE_MEASUREMENT_TIMEOUT,
    RANGE_MEASUREMENT_OUT_OF_RANGE,
} range_measurement_status_t;

static const uint led_output_gpios[] = {
    LEFT_A_GPIO,
    LEFT_B_GPIO,
    RIGHT_A_GPIO,
    RIGHT_B_GPIO,
};

static const uint motor_enable_gpios[] = {
    L298N_ENA_GPIO,
    L298N_ENB_GPIO,
};

static const uint motor_direction_gpios[] = {
    L298N_IN1_GPIO,
    L298N_IN2_GPIO,
    L298N_IN3_GPIO,
    L298N_IN4_GPIO,
};

static const led_test_step_t led_test_steps[] = {
    {"p idle: all LEDs off", {0, 0, 0, 0}, IDLE_DURATION_MS},
    {"p left A LED: full brightness", {255, 0, 0, 0}, STEP_DURATION_MS},
    {"p left B LED: full brightness", {0, 255, 0, 0}, STEP_DURATION_MS},
    {"p right A LED: full brightness", {0, 0, 255, 0}, STEP_DURATION_MS},
    {"p right B LED: full brightness", {0, 0, 0, 255}, STEP_DURATION_MS},
    {"p both A LEDs: 55% brightness", {140, 0, 140, 0}, STEP_DURATION_MS},
    {"p both B LEDs: 55% brightness", {0, 140, 0, 140}, STEP_DURATION_MS},
    {"p idle: all LEDs off", {0, 0, 0, 0}, IDLE_DURATION_MS},
};

static redbot_watchdog_t motor_watchdog;
static char host_uart_frame[HOST_UART_FRAME_CAPACITY];
static size_t host_uart_frame_length;
static bool host_uart_frame_too_long;
static bool host_uart_frame_invalid;
static uint16_t motor_pwm_top;

static void turn_motor_outputs_off(void);
static void turn_led_outputs_off(void);
static void apply_motor_commands(float left_command, float right_command);
static void refresh_motor_watchdog_or_panic(uint32_t now_ms);
static void initialize_range_sensor(void);
static void send_range_measurement(void);
static void apply_wheel_targets_to_motors(
    float left_rad_s,
    float right_rad_s
);
static void apply_led_levels(const redbot_led_levels_t *levels);

static void initialize_host_uart(void) {
    gpio_set_function(
        HOST_UART_TX_GPIO,
        UART_FUNCSEL_NUM(uart1, HOST_UART_TX_GPIO)
    );
    gpio_set_function(
        HOST_UART_RX_GPIO,
        UART_FUNCSEL_NUM(uart1, HOST_UART_RX_GPIO)
    );
    uart_init(uart1, HOST_UART_BAUD);
    uart_set_format(uart1, 8, 1, UART_PARITY_NONE);
}

static void initialize_debug_uart(void) {
    gpio_set_function(
        DEBUG_UART_TX_GPIO,
        UART_FUNCSEL_NUM(uart0, DEBUG_UART_TX_GPIO)
    );
    gpio_set_function(
        DEBUG_UART_RX_GPIO,
        UART_FUNCSEL_NUM(uart0, DEBUG_UART_RX_GPIO)
    );
    uart_init(uart0, DEBUG_UART_BAUD);
    uart_set_format(uart0, 8, 1, UART_PARITY_NONE);
}

static void debug_message(const char *message) {
    uart_puts(uart0, message);
    uart_puts(uart0, "\r\n");
}

static void initialize_range_sensor(void) {
    gpio_init(RANGE_TRIGGER_GPIO);
    gpio_set_dir(RANGE_TRIGGER_GPIO, GPIO_OUT);
    gpio_put(RANGE_TRIGGER_GPIO, false);

    gpio_init(RANGE_ECHO_GPIO);
    gpio_set_dir(RANGE_ECHO_GPIO, GPIO_IN);
    gpio_pull_down(RANGE_ECHO_GPIO);
}

static range_measurement_status_t measure_range_mm(uint32_t *distance_mm) {
    gpio_put(RANGE_TRIGGER_GPIO, false);
    busy_wait_us_32(2);
    gpio_put(RANGE_TRIGGER_GPIO, true);
    busy_wait_us_32(10);
    gpio_put(RANGE_TRIGGER_GPIO, false);

    const uint32_t echo_wait_started_us = time_us_32();
    while (!gpio_get(RANGE_ECHO_GPIO)) {
        if ((uint32_t)(time_us_32() - echo_wait_started_us) >=
            RANGE_ECHO_TIMEOUT_US) {
            return RANGE_MEASUREMENT_TIMEOUT;
        }
    }

    const uint32_t echo_pulse_started_us = time_us_32();
    while (gpio_get(RANGE_ECHO_GPIO)) {
        if ((uint32_t)(time_us_32() - echo_pulse_started_us) >=
            RANGE_ECHO_TIMEOUT_US) {
            return RANGE_MEASUREMENT_TIMEOUT;
        }
    }

    const uint32_t echo_pulse_us =
        (uint32_t)(time_us_32() - echo_pulse_started_us);
    if (!redbot_hcsr04_pulse_to_distance_mm(echo_pulse_us, distance_mm)) {
        return RANGE_MEASUREMENT_OUT_OF_RANGE;
    }
    return RANGE_MEASUREMENT_OK;
}

static void send_range_measurement(void) {
    uint32_t distance_mm;
    const range_measurement_status_t status =
        measure_range_mm(&distance_mm);
    if (status == RANGE_MEASUREMENT_TIMEOUT) {
        uart_puts(uart1, "R,timeout\n");
        return;
    }
    if (status == RANGE_MEASUREMENT_OUT_OF_RANGE) {
        uart_puts(uart1, "R,out_of_range\n");
        return;
    }

    char frame[16];
    const int frame_length = snprintf(
        frame,
        sizeof(frame),
        "R,%lu\n",
        (unsigned long)distance_mm
    );
    if (frame_length < 0 || (size_t)frame_length >= sizeof(frame)) {
        panic("Could not format the Pico range frame");
    }
    uart_puts(uart1, frame);
}

static void receive_host_uart_frames(
    host_control_state_t *host_control,
    bool motor_paused,
    uint32_t now_ms,
    bool *motor_watchdog_expiry_logged,
    bool *led_host_control_active
) {
    while (uart_is_readable(uart1)) {
        const int character = uart_getc(uart1);
        if (character < 0) {
            continue;
        }

        if (character == '\r') {
            continue;
        }

        if (character == '\n') {
            if (host_uart_frame_too_long) {
                debug_message("Host UART1 frame too long; discarded");
            } else if (host_uart_frame_invalid) {
                debug_message("Host UART1 frame contains invalid characters");
            } else {
                host_uart_frame[host_uart_frame_length] = '\0';
                float left_rad_s;
                float right_rad_s;
                if (redbot_wheel_target_parse(
                        host_uart_frame,
                        &left_rad_s,
                        &right_rad_s
                    )) {
                    host_control->active = true;
                    host_control->left_rad_s = left_rad_s;
                    host_control->right_rad_s = right_rad_s;
                    refresh_motor_watchdog_or_panic(now_ms);
                    if (!motor_paused) {
                        apply_wheel_targets_to_motors(
                            left_rad_s,
                            right_rad_s
                        );
                    }
                    *motor_watchdog_expiry_logged = false;
                    uart_puts(uart0, "Host UART1 motor target: ");
                    uart_puts(uart0, host_uart_frame);
                    uart_puts(uart0, "\r\n");
                } else {
                    redbot_led_levels_t levels;
                    if (redbot_led_command_parse(host_uart_frame, &levels)) {
                        apply_led_levels(&levels);
                        *led_host_control_active = true;
                        uart_puts(uart0, "Host UART1 LED levels: ");
                        uart_puts(uart0, host_uart_frame);
                        uart_puts(uart0, "\r\n");
                    } else {
                        debug_message("Host UART1 frame invalid; discarded");
                    }
                }
            }

            host_uart_frame_length = 0;
            host_uart_frame_too_long = false;
            host_uart_frame_invalid = false;
            continue;
        }

        if (character < ' ' || character > '~') {
            host_uart_frame_invalid = true;
            continue;
        }
        if (host_uart_frame_too_long || host_uart_frame_invalid) {
            continue;
        }
        if (host_uart_frame_length >= sizeof(host_uart_frame) - 1U) {
            host_uart_frame_too_long = true;
            continue;
        }

        host_uart_frame[host_uart_frame_length] = (char)character;
        ++host_uart_frame_length;
    }
}

static void turn_motor_outputs_off(void) {
    pwm_set_gpio_level(L298N_ENA_GPIO, 0);
    pwm_set_gpio_level(L298N_ENB_GPIO, 0);
}

static void turn_led_outputs_off(void) {
    for (size_t index = 0;
         index < sizeof(led_output_gpios) / sizeof(led_output_gpios[0]);
         ++index) {
        pwm_set_gpio_level(led_output_gpios[index], 0);
    }
}

static void initialize_led_pwm_outputs(void) {
    bool initialized_slices[NUM_PWM_SLICES] = {false};

    for (size_t index = 0;
         index < sizeof(led_output_gpios) / sizeof(led_output_gpios[0]);
         ++index) {
        const uint gpio = led_output_gpios[index];
        const uint slice = pwm_gpio_to_slice_num(gpio);

        if (!initialized_slices[slice]) {
            pwm_config config = pwm_get_default_config();
            pwm_config_set_wrap(&config, LED_PWM_TOP);
            pwm_config_set_clkdiv(&config, LED_PWM_CLOCK_DIVIDER);
            pwm_init(slice, &config, false);
            initialized_slices[slice] = true;
        }

        gpio_set_function(gpio, GPIO_FUNC_PWM);
        pwm_set_gpio_level(gpio, 0);
    }

    for (uint slice = 0; slice < NUM_PWM_SLICES; ++slice) {
        if (initialized_slices[slice]) {
            pwm_set_enabled(slice, true);
        }
    }
}

static void initialize_motor_outputs(void) {
    for (size_t index = 0;
         index < sizeof(motor_enable_gpios) /
             sizeof(motor_enable_gpios[0]);
         ++index) {
        const uint gpio = motor_enable_gpios[index];
        gpio_init(gpio);
        gpio_set_dir(gpio, GPIO_OUT);
        gpio_put(gpio, false);
    }

    for (size_t index = 0;
         index < sizeof(motor_direction_gpios) /
             sizeof(motor_direction_gpios[0]);
         ++index) {
        const uint gpio = motor_direction_gpios[index];
        gpio_init(gpio);
        gpio_set_dir(gpio, GPIO_OUT);
        gpio_put(gpio, false);
    }

    const uint32_t period_cycles =
        clock_get_hz(clk_sys) / MOTOR_PWM_FREQUENCY_HZ;
    if (period_cycles < 2U || period_cycles - 1U > UINT16_MAX) {
        panic("System clock cannot produce the configured motor PWM");
    }
    motor_pwm_top = (uint16_t)(period_cycles - 1U);

    bool initialized_slices[NUM_PWM_SLICES] = {false};
    for (size_t index = 0;
         index < sizeof(motor_enable_gpios) /
             sizeof(motor_enable_gpios[0]);
         ++index) {
        const uint gpio = motor_enable_gpios[index];
        const uint slice = pwm_gpio_to_slice_num(gpio);

        if (!initialized_slices[slice]) {
            pwm_config config = pwm_get_default_config();
            pwm_config_set_wrap(&config, motor_pwm_top);
            pwm_config_set_clkdiv(&config, MOTOR_PWM_CLOCK_DIVIDER);
            pwm_init(slice, &config, false);
            initialized_slices[slice] = true;
        }

        gpio_set_function(gpio, GPIO_FUNC_PWM);
        pwm_set_gpio_level(gpio, 0);
    }

    for (uint slice = 0; slice < NUM_PWM_SLICES; ++slice) {
        if (initialized_slices[slice]) {
            pwm_set_enabled(slice, true);
        }
    }
}

static void apply_motor_commands(float left_command, float right_command) {
    redbot_hbridge_output_t left_output;
    redbot_hbridge_output_t right_output;

    if (!redbot_hbridge_map_command(left_command, &left_output) ||
        !redbot_hbridge_map_command(right_command, &right_output)) {
        turn_motor_outputs_off();
        panic("Invalid command for the Pico L298N motor outputs");
    }

    const uint16_t left_level =
        (uint16_t)(left_output.pwm_duty * (float)motor_pwm_top + 0.5f);
    const uint16_t right_level =
        (uint16_t)(right_output.pwm_duty * (float)motor_pwm_top + 0.5f);

    pwm_set_gpio_level(L298N_ENA_GPIO, 0);
    pwm_set_gpio_level(L298N_ENB_GPIO, 0);
    sleep_us(MOTOR_DIRECTION_DEAD_TIME_US);
    gpio_put(L298N_IN1_GPIO, left_output.input_a);
    gpio_put(L298N_IN2_GPIO, left_output.input_b);
    gpio_put(L298N_IN3_GPIO, right_output.input_a);
    gpio_put(L298N_IN4_GPIO, right_output.input_b);
    pwm_set_gpio_level(L298N_ENA_GPIO, left_level);
    pwm_set_gpio_level(L298N_ENB_GPIO, right_level);
}

static void apply_wheel_targets_to_motors(
    float left_rad_s,
    float right_rad_s
) {
    float left_command;
    float right_command;
    if (!redbot_hbridge_normalize_wheel_target(
            left_rad_s,
            MOTOR_FULL_SCALE_RAD_S,
            &left_command
        ) ||
        !redbot_hbridge_normalize_wheel_target(
            right_rad_s,
            MOTOR_FULL_SCALE_RAD_S,
            &right_command
        )) {
        turn_motor_outputs_off();
        panic("Invalid wheel target for the Pico L298N motor outputs");
    }

    apply_motor_commands(left_command, right_command);
}

static void apply_led_levels(const redbot_led_levels_t *levels) {
    pwm_set_gpio_level(LEFT_A_GPIO, levels->left_a);
    pwm_set_gpio_level(LEFT_B_GPIO, levels->left_b);
    pwm_set_gpio_level(RIGHT_A_GPIO, levels->right_a);
    pwm_set_gpio_level(RIGHT_B_GPIO, levels->right_b);
}

static void refresh_motor_watchdog_or_panic(uint32_t now_ms) {
    if (!redbot_watchdog_refresh(&motor_watchdog, now_ms)) {
        turn_motor_outputs_off();
        panic("Could not refresh the Pico motor watchdog");
    }
}

static void begin_led_test_step(const led_test_step_t *step) {
    apply_led_levels(&step->levels);
    debug_message(step->name);
}

static bool read_input_pressed(uint gpio, bool active_low) {
    const bool level_high = gpio_get(gpio) != 0;
    return active_low ? !level_high : level_high;
}

static void initialize_debounced_input(
    debounced_input_state_t *input,
    uint gpio,
    bool active_low,
    uint32_t now_ms
) {
    gpio_init(gpio);
    gpio_set_dir(gpio, GPIO_IN);
    if (active_low) {
        gpio_pull_up(gpio);
    } else {
        gpio_pull_down(gpio);
    }

    const bool pressed = read_input_pressed(gpio, active_low);
    input->raw_pressed = pressed;
    input->stable_pressed = pressed;
    input->raw_change_ms = now_ms;
}

static bool update_debounced_input(
    debounced_input_state_t *input,
    uint gpio,
    bool active_low,
    uint32_t now_ms
) {
    const bool raw_pressed = read_input_pressed(gpio, active_low);

    if (raw_pressed != input->raw_pressed) {
        input->raw_pressed = raw_pressed;
        input->raw_change_ms = now_ms;
    }

    if (input->raw_pressed != input->stable_pressed &&
        (uint32_t)(now_ms - input->raw_change_ms) >= BUTTON_DEBOUNCE_MS) {
        input->stable_pressed = input->raw_pressed;
        return true;
    }

    return false;
}

static void send_button_state(bool pressed) {
    uart_puts(uart1, pressed ? "B,1\n" : "B,0\n");
}

static void send_bumper_state(bool front_pressed, bool rear_pressed) {
    char frame[12];
    const int frame_length = snprintf(
        frame,
        sizeof(frame),
        "C,%u,%u\n",
        front_pressed ? 1U : 0U,
        rear_pressed ? 1U : 0U
    );
    if (frame_length < 0 || (size_t)frame_length >= sizeof(frame)) {
        panic("Could not format the Pico bumper frame");
    }
    uart_puts(uart1, frame);
}

int main(void) {
    initialize_debug_uart();
    initialize_host_uart();
    debug_message("RedBot Pico 2 W motor and LED controller started");
    debug_message("UART0: GP16 TX, GP17 RX, 115200 baud, 8N1");
    debug_message("Host UART1 configured: GP8 TX, GP9 RX, 115200 baud, 8N1");

    initialize_led_pwm_outputs();
    initialize_motor_outputs();
    initialize_range_sensor();
    turn_led_outputs_off();
    turn_motor_outputs_off();
    debug_message(
        "L298N outputs disabled; HC-SR04 GP20/GP21; bumpers GP1/GP15"
    );

    uint32_t now_ms = to_ms_since_boot(get_absolute_time());
    if (!redbot_watchdog_init(&motor_watchdog, COMMAND_TIMEOUT_MS)) {
        panic("Could not initialize the Pico motor watchdog");
    }

    debounced_input_state_t button;
    debounced_input_state_t front_bumper;
    debounced_input_state_t rear_bumper;
    initialize_debounced_input(
        &button,
        BUTTON_GPIO,
        false,
        now_ms
    );
    initialize_debounced_input(
        &front_bumper,
        FRONT_BUMPER_GPIO,
        false,
        now_ms
    );
    initialize_debounced_input(
        &rear_bumper,
        REAR_BUMPER_GPIO,
        false,
        now_ms
    );
    send_button_state(button.stable_pressed);
    send_bumper_state(
        front_bumper.stable_pressed,
        rear_bumper.stable_pressed
    );
    uint32_t last_button_report_ms = now_ms;
    uint32_t last_bumper_report_ms = now_ms;

    const size_t led_test_step_count =
        sizeof(led_test_steps) / sizeof(led_test_steps[0]);
    size_t led_test_step_index = 0;
    uint32_t led_test_step_started_ms = now_ms;
    bool motor_paused = false;
    bool motor_watchdog_expiry_logged = false;
    bool led_host_control_active = false;
    uint32_t last_range_measurement_ms =
        now_ms - RANGE_SAMPLE_INTERVAL_MS;
    host_control_state_t host_control = {false, 0.0f, 0.0f};

    begin_led_test_step(&led_test_steps[led_test_step_index]);

    while (true) {
        now_ms = to_ms_since_boot(get_absolute_time());
        receive_host_uart_frames(
            &host_control,
            motor_paused,
            now_ms,
            &motor_watchdog_expiry_logged,
            &led_host_control_active
        );

        const bool button_changed = update_debounced_input(
            &button,
            BUTTON_GPIO,
            false,
            now_ms
        );
        const bool front_bumper_changed = update_debounced_input(
            &front_bumper,
            FRONT_BUMPER_GPIO,
            false,
            now_ms
        );
        const bool rear_bumper_changed = update_debounced_input(
            &rear_bumper,
            REAR_BUMPER_GPIO,
            false,
            now_ms
        );
        if (button_changed) {
            send_button_state(button.stable_pressed);
            last_button_report_ms = now_ms;
        } else if (
            (uint32_t)(now_ms - last_button_report_ms) >=
            BUTTON_REPORT_INTERVAL_MS
        ) {
            send_button_state(button.stable_pressed);
            last_button_report_ms = now_ms;
        }

        if (front_bumper_changed || rear_bumper_changed) {
            send_bumper_state(
                front_bumper.stable_pressed,
                rear_bumper.stable_pressed
            );
            last_bumper_report_ms = now_ms;
        } else if (
            (uint32_t)(now_ms - last_bumper_report_ms) >=
            BUMPER_REPORT_INTERVAL_MS
        ) {
            send_bumper_state(
                front_bumper.stable_pressed,
                rear_bumper.stable_pressed
            );
            last_bumper_report_ms = now_ms;
        }

        if (button_changed && button.stable_pressed) {
            if (motor_paused) {
                motor_paused = false;
                debug_message("button: motor output resumed");
                if (host_control.active) {
                    bool expired = false;
                    if (!redbot_watchdog_expired(
                            &motor_watchdog,
                            now_ms,
                            &expired
                        )) {
                        turn_motor_outputs_off();
                        panic("Could not check the Pico motor watchdog");
                    }
                    if (expired) {
                        turn_motor_outputs_off();
                    } else {
                        apply_wheel_targets_to_motors(
                            host_control.left_rad_s,
                            host_control.right_rad_s
                        );
                    }
                    motor_watchdog_expiry_logged = expired;
                } else {
                    turn_motor_outputs_off();
                }
            } else {
                motor_paused = true;
                turn_motor_outputs_off();
                debug_message(
                    "button: motor output paused; LED subsystem unchanged"
                );
            }
        }

        if (!led_host_control_active &&
            (uint32_t)(now_ms - led_test_step_started_ms) >=
                led_test_steps[led_test_step_index].duration_ms) {
            led_test_step_index =
                (led_test_step_index + 1U) % led_test_step_count;
            led_test_step_started_ms = now_ms;
            begin_led_test_step(&led_test_steps[led_test_step_index]);
        }

        if ((uint32_t)(now_ms - last_range_measurement_ms) >=
            RANGE_SAMPLE_INTERVAL_MS) {
            last_range_measurement_ms = now_ms;
            send_range_measurement();
        }

        bool expired = false;
        if (!redbot_watchdog_expired(
                &motor_watchdog,
                now_ms,
                &expired
            )) {
            turn_motor_outputs_off();
            panic("Could not check the Pico motor watchdog");
        }
        if (expired) {
            turn_motor_outputs_off();
            if (!motor_watchdog_expiry_logged) {
                debug_message("motor watchdog expired; motor outputs off");
                motor_watchdog_expiry_logged = true;
            }
        }

        sleep_ms(LOOP_INTERVAL_MS);
    }
}
