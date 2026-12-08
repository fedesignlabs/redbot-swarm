#include "hardware/pwm.h"
#include "hardware/uart.h"
#include "pico/platform.h"
#include "pico/stdlib.h"
#include "redbot/hbridge.h"
#include "redbot/watchdog.h"

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

enum {
    LEFT_A_GPIO = 0,
    LEFT_B_GPIO = 2,
    RIGHT_A_GPIO = 3,
    RIGHT_B_GPIO = 4,
    BUTTON_GPIO = 14,
    HOST_UART_TX_GPIO = 8,
    HOST_UART_RX_GPIO = 9,
    HOST_UART_BAUD = 115200,
    DEBUG_UART_TX_GPIO = 16,
    DEBUG_UART_RX_GPIO = 17,
    DEBUG_UART_BAUD = 115200,
    PWM_TOP = 255,
    BUTTON_DEBOUNCE_MS = 30,
    COMMAND_TIMEOUT_MS = 800,
    STEP_DURATION_MS = 1800,
    IDLE_DURATION_MS = 1000,
    LOOP_INTERVAL_MS = 10
};

#define PWM_CLOCK_DIVIDER 125.0f

typedef struct {
    const char *name;
    float left_command;
    float right_command;
    uint32_t duration_ms;
    bool refresh_command;
} test_step_t;

typedef struct {
    bool raw_pressed;
    bool stable_pressed;
    uint32_t raw_change_ms;
} button_state_t;

static const uint output_gpios[] = {
    LEFT_A_GPIO,
    LEFT_B_GPIO,
    RIGHT_A_GPIO,
    RIGHT_B_GPIO,
};

static const test_step_t test_steps[] = {
    {"idle: all outputs off", 0.0f, 0.0f, IDLE_DURATION_MS, true},
    {"left forward: 65% duty", 0.65f, 0.0f, STEP_DURATION_MS, true},
    {"left reverse: 65% duty", -0.65f, 0.0f, STEP_DURATION_MS, true},
    {"right forward: 65% duty", 0.0f, 0.65f, STEP_DURATION_MS, true},
    {"right reverse: 65% duty", 0.0f, -0.65f, STEP_DURATION_MS, true},
    {"both forward: 55% duty", 0.55f, 0.55f, STEP_DURATION_MS, true},
    {"opposite directions: 55% duty", 0.55f, -0.55f, STEP_DURATION_MS, true},
    /* Stop refreshing the watchdog to simulate lost host commands. */
    {"simulated command loss: watchdog test", 0.65f, 0.0f, STEP_DURATION_MS, false},
    {"idle: all outputs off", 0.0f, 0.0f, IDLE_DURATION_MS, true},
};

static redbot_watchdog_t command_watchdog;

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

static void turn_outputs_off(void) {
    pwm_set_gpio_level(LEFT_A_GPIO, 0);
    pwm_set_gpio_level(LEFT_B_GPIO, 0);
    pwm_set_gpio_level(RIGHT_A_GPIO, 0);
    pwm_set_gpio_level(RIGHT_B_GPIO, 0);
}

static void initialize_pwm_outputs(void) {
    bool initialized_slices[NUM_PWM_SLICES] = {false};

    for (size_t index = 0; index < sizeof(output_gpios) / sizeof(output_gpios[0]); ++index) {
        const uint gpio = output_gpios[index];
        const uint slice = pwm_gpio_to_slice_num(gpio);

        if (!initialized_slices[slice]) {
            pwm_config config = pwm_get_default_config();
            pwm_config_set_wrap(&config, PWM_TOP);
            pwm_config_set_clkdiv(&config, PWM_CLOCK_DIVIDER);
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
        turn_outputs_off();
        panic("Invalid command in the Pico LED test sequence");
    }

    const uint16_t left_level =
        (uint16_t)(left_output.pwm_duty * (float)PWM_TOP + 0.5f);
    const uint16_t right_level =
        (uint16_t)(right_output.pwm_duty * (float)PWM_TOP + 0.5f);

    pwm_set_gpio_level(LEFT_A_GPIO, left_output.input_a ? left_level : 0);
    pwm_set_gpio_level(LEFT_B_GPIO, left_output.input_b ? left_level : 0);
    pwm_set_gpio_level(RIGHT_A_GPIO, right_output.input_a ? right_level : 0);
    pwm_set_gpio_level(RIGHT_B_GPIO, right_output.input_b ? right_level : 0);
}

static void refresh_watchdog_or_panic(uint32_t now_ms) {
    if (!redbot_watchdog_refresh(&command_watchdog, now_ms)) {
        turn_outputs_off();
        panic("Could not refresh the Pico LED test watchdog");
    }
}

static void begin_step(const test_step_t *step, uint32_t now_ms) {
    apply_motor_commands(step->left_command, step->right_command);
    refresh_watchdog_or_panic(now_ms);
    debug_message(step->name);
    if (!step->refresh_command) {
        debug_message("command refresh stopped; watchdog should turn outputs off");
    }
}

static void initialize_button(button_state_t *button, uint32_t now_ms) {
    gpio_init(BUTTON_GPIO);
    gpio_set_dir(BUTTON_GPIO, GPIO_IN);
    gpio_pull_down(BUTTON_GPIO);

    const bool pressed = gpio_get(BUTTON_GPIO) != 0;
    button->raw_pressed = pressed;
    button->stable_pressed = pressed;
    button->raw_change_ms = now_ms;
}

static bool button_press_event(button_state_t *button, uint32_t now_ms) {
    const bool raw_pressed = gpio_get(BUTTON_GPIO) != 0;

    if (raw_pressed != button->raw_pressed) {
        button->raw_pressed = raw_pressed;
        button->raw_change_ms = now_ms;
    }

    if (button->raw_pressed != button->stable_pressed &&
        (uint32_t)(now_ms - button->raw_change_ms) >= BUTTON_DEBOUNCE_MS) {
        button->stable_pressed = button->raw_pressed;
        return button->stable_pressed;
    }

    return false;
}

int main(void) {
    initialize_debug_uart();
    initialize_host_uart();
    debug_message("RedBot Pico 2 W LED test started");
    debug_message("UART0: GP16 TX, GP17 RX, 115200 baud, 8N1");
    debug_message("Host UART1 configured: GP8 TX, GP9 RX, 115200 baud, 8N1");

    initialize_pwm_outputs();
    turn_outputs_off();
    debug_message("PWM outputs initialized; sequence starts automatically");

    uint32_t now_ms = to_ms_since_boot(get_absolute_time());
    if (!redbot_watchdog_init(&command_watchdog, COMMAND_TIMEOUT_MS)) {
        panic("Could not initialize the Pico LED test watchdog");
    }

    button_state_t button;
    initialize_button(&button, now_ms);

    const size_t step_count = sizeof(test_steps) / sizeof(test_steps[0]);
    size_t step_index = 0;
    uint32_t step_started_ms = now_ms;
    uint32_t paused_at_ms = 0;
    bool paused = false;
    bool watchdog_expiry_logged = false;

    begin_step(&test_steps[step_index], now_ms);

    while (true) {
        now_ms = to_ms_since_boot(get_absolute_time());

        if (button_press_event(&button, now_ms)) {
            if (paused) {
                paused = false;
                step_started_ms += (uint32_t)(now_ms - paused_at_ms);
                debug_message("button: resumed");
                begin_step(&test_steps[step_index], now_ms);
                watchdog_expiry_logged = false;
            } else {
                paused = true;
                paused_at_ms = now_ms;
                turn_outputs_off();
                debug_message("button: paused; all outputs off");
            }
        }

        if (!paused &&
            (uint32_t)(now_ms - step_started_ms) >= test_steps[step_index].duration_ms) {
            step_index = (step_index + 1U) % step_count;
            step_started_ms = now_ms;
            begin_step(&test_steps[step_index], now_ms);
            watchdog_expiry_logged = false;
        }

        if (!paused) {
            if (test_steps[step_index].refresh_command) {
                refresh_watchdog_or_panic(now_ms);
            }

            bool expired = false;
            if (!redbot_watchdog_expired(&command_watchdog, now_ms, &expired)) {
                turn_outputs_off();
                panic("Could not check the Pico LED test watchdog");
            }
            if (expired) {
                turn_outputs_off();
                if (!watchdog_expiry_logged) {
                    debug_message("watchdog expired; all outputs off");
                    watchdog_expiry_logged = true;
                }
            }
        }

        sleep_ms(LOOP_INTERVAL_MS);
    }
}
