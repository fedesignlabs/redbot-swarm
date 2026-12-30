#include "hardware/i2c.h"
#include "hardware/pwm.h"
#include "hcsr04.h"
#include "ina260.h"
#include "mcp23017.h"
#include "mpu6050.h"
#include "pico/stdio_uart.h"
#include "pico/stdlib.h"
#include "quadrature_encoder.h"
#include "redbot/board_pins.h"
#include "redbot/hbridge.h"
#include "sht4x.h"

#include <math.h>
#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>
#include <stdio.h>

#define COUNT_OF_ARRAY(array) (sizeof(array) / sizeof((array)[0]))
#define ACCEL_COUNTS_PER_G 16384.0f
#define GYRO_COUNTS_PER_DEG_S 131.0f

enum {
    DEBUG_BAUD = 115200,
    DEBOUNCE_MS = 30,
    SENSOR_REPORT_INTERVAL_MS = 1000,
    LED_STEP_MS = 700,
    MOTOR_START_DELAY_MS = 3000,
    MOTOR_DUTY_START_PERCENT = 20,
    MOTOR_DUTY_STEP_PERCENT = 10,
    MOTOR_DUTY_MAX_PERCENT = 100,
    MOTOR_DUTY_HOLD_MS = 2000,
    MOTOR_PAUSE_MS = 750,
    MOTOR_PWM_WRAP = 6249,
    RANGE_TIMEOUT_US = 30000,
    IMU_ADDRESS = 0x68,
    IMU_WHO_AM_I = 0x75,
    IMU_TIMEOUT_US = 3000,
    SHT41_ADDRESS = 0x44,
    INA260_ADDRESS = 0x40,
    MCP23017_ADDRESS = 0x20,
};

typedef struct {
    uint pin;
    const char *name;
    bool raw;
    bool pressed;
    uint32_t changed_at_ms;
} input_t;

typedef struct {
    uint pin;
    const char *name;
} led_t;

typedef struct {
    const char *name;
    int left_direction;
    int right_direction;
} motor_step_t;

static input_t button = {.pin = REDBOT_PIN_BUTTON, .name = "button"};
static input_t front_bumper = {
    .pin = REDBOT_PIN_FRONT_BUMPER, .name = "front bumper"
};
static input_t rear_bumper = {
    .pin = REDBOT_PIN_REAR_BUMPER, .name = "rear bumper"
};

static const led_t leds[] = {
    {REDBOT_PIN_LED_LEFT_A, "left A"},
    {REDBOT_PIN_LED_LEFT_B, "left B"},
    {REDBOT_PIN_LED_RIGHT_A, "right A"},
    {REDBOT_PIN_LED_RIGHT_B, "right B"},
};

static const uint motor_enable_pins[] = {
    REDBOT_PIN_MOTOR_LEFT_ENABLE,
    REDBOT_PIN_MOTOR_RIGHT_ENABLE,
};

static const uint motor_direction_pins[] = {
    REDBOT_PIN_MOTOR_LEFT_IN1,
    REDBOT_PIN_MOTOR_LEFT_IN2,
    REDBOT_PIN_MOTOR_RIGHT_IN3,
    REDBOT_PIN_MOTOR_RIGHT_IN4,
};

static const motor_step_t motor_steps[] = {
    {"left forward", 1, 0},
    {"left reverse", -1, 0},
    {"right forward", 0, 1},
    {"right reverse", 0, -1},
    {"both forward", 1, 1},
    {"both reverse", -1, -1},
};

static quadrature_encoder_t left_encoder;
static quadrature_encoder_t right_encoder;

static uint32_t now_ms(void) {
    return to_ms_since_boot(get_absolute_time());
}

static void initialize_output(uint pin) {
    gpio_init(pin);
    gpio_put(pin, false);
    gpio_set_dir(pin, GPIO_OUT);
}

static void stop_motors(void) {
    for (size_t i = 0; i < COUNT_OF_ARRAY(motor_enable_pins); ++i) {
        pwm_set_gpio_level(motor_enable_pins[i], 0);
    }
    for (size_t i = 0; i < COUNT_OF_ARRAY(motor_direction_pins); ++i) {
        gpio_put(motor_direction_pins[i], false);
    }
}

static void initialize_motors(void) {
    for (size_t i = 0; i < COUNT_OF_ARRAY(motor_direction_pins); ++i) {
        initialize_output(motor_direction_pins[i]);
    }
    for (size_t i = 0; i < COUNT_OF_ARRAY(motor_enable_pins); ++i) {
        const uint pin = motor_enable_pins[i];
        initialize_output(pin);
        const uint slice = pwm_gpio_to_slice_num(pin);
        pwm_set_wrap(slice, MOTOR_PWM_WRAP);
        pwm_set_gpio_level(pin, 0);
        gpio_set_function(pin, GPIO_FUNC_PWM);
        pwm_set_enabled(slice, true);
    }
}

static void drive_motor(uint enable, uint input_a, uint input_b, float effort) {
    redbot_hbridge_output_t output;
    if (!redbot_hbridge_map_command(effort, &output)) {
        stop_motors();
        panic("Invalid motor effort");
    }
    gpio_put(input_a, output.input_a);
    gpio_put(input_b, output.input_b);
    pwm_set_gpio_level(
        enable, (uint16_t)(output.pwm_duty * (float)MOTOR_PWM_WRAP + 0.5f)
    );
}

static void initialize_input(input_t *input) {
    gpio_init(input->pin);
    gpio_set_dir(input->pin, GPIO_IN);
    gpio_pull_down(input->pin);
    sleep_ms(1);
    input->raw = gpio_get(input->pin);
    input->pressed = input->raw;
    input->changed_at_ms = now_ms();
    printf("INPUT  %s: %s%s\n", input->name,
           input->pressed ? "pressed" : "released",
           input->pressed ? " at boot; check for a stuck or miswired switch" : "");
}

static bool update_input(input_t *input) {
    const uint32_t now = now_ms();
    const bool raw = gpio_get(input->pin);
    if (raw != input->raw) {
        input->raw = raw;
        input->changed_at_ms = now;
    }
    if (input->pressed == input->raw ||
        now - input->changed_at_ms < DEBOUNCE_MS) {
        return false;
    }
    input->pressed = input->raw;
    printf("INPUT  %s: %s\n", input->name,
           input->pressed ? "pressed" : "released");
    return true;
}

static bool poll_button_press(void) {
    (void)update_input(&front_bumper);
    (void)update_input(&rear_bumper);
    return update_input(&button) && button.pressed;
}

static void run_led_sequence(void) {
    for (size_t i = 0; i < COUNT_OF_ARRAY(leds); ++i) {
        printf("LED    %s (GP%u) should be on\n", leds[i].name, leds[i].pin);
        gpio_put(leds[i].pin, true);
        // Consume presses here so they cannot start the motors afterwards.
        const uint32_t started = now_ms();
        while (now_ms() - started < LED_STEP_MS) {
            (void)poll_button_press();
            sleep_ms(1);
        }
        gpio_put(leds[i].pin, false);
    }
    printf("LED    sequence finished; all LEDs should be off\n");
}

static bool wait_unless_stopped(uint32_t duration_ms) {
    const uint32_t started = now_ms();
    while (now_ms() - started < duration_ms) {
        if (poll_button_press() || front_bumper.pressed || rear_bumper.pressed) {
            return false;
        }
        sleep_ms(1);
    }
    return true;
}

static bool ramp_motors(const motor_step_t *step) {
    for (int duty = MOTOR_DUTY_START_PERCENT; duty <= MOTOR_DUTY_MAX_PERCENT;
         duty += MOTOR_DUTY_STEP_PERCENT) {
        const float effort = (float)duty / 100.0f;
        printf("MOTOR  %s: %d%% duty\n", step->name, duty);
        drive_motor(REDBOT_PIN_MOTOR_LEFT_ENABLE, REDBOT_PIN_MOTOR_LEFT_IN1,
                    REDBOT_PIN_MOTOR_LEFT_IN2,
                    (float)step->left_direction * effort);
        drive_motor(REDBOT_PIN_MOTOR_RIGHT_ENABLE, REDBOT_PIN_MOTOR_RIGHT_IN3,
                    REDBOT_PIN_MOTOR_RIGHT_IN4,
                    (float)step->right_direction * effort);
        if (!wait_unless_stopped(MOTOR_DUTY_HOLD_MS)) {
            stop_motors();
            return false;
        }
    }
    stop_motors();
    return true;
}

static void run_motor_sequence(void) {
    if (front_bumper.pressed || rear_bumper.pressed) {
        printf("MOTOR  ERROR: not started; release both bumpers first\n");
        return;
    }
    printf("MOTOR  starting in %d s; raise the wheels. "
           "Button or bumper stops.\n", MOTOR_START_DELAY_MS / 1000);
    bool completed = wait_unless_stopped(MOTOR_START_DELAY_MS);
    for (size_t i = 0; completed && i < COUNT_OF_ARRAY(motor_steps); ++i) {
        completed = ramp_motors(&motor_steps[i]) &&
                    wait_unless_stopped(MOTOR_PAUSE_MS);
    }
    printf("MOTOR  sequence %s; outputs off\n",
           completed ? "finished" : "stopped by input");
}

static bool wait_for_echo_level(bool level, uint32_t *elapsed_us) {
    const uint32_t started = time_us_32();
    do {
        *elapsed_us = time_us_32() - started;
        if (gpio_get(REDBOT_PIN_RANGE_ECHO) == level) {
            return true;
        }
    } while (*elapsed_us < RANGE_TIMEOUT_US);
    return false;
}

static void report_range(void) {
    if (gpio_get(REDBOT_PIN_RANGE_ECHO)) {
        printf("RANGE  ERROR: ECHO is high before the trigger; check wiring\n");
        return;
    }
    gpio_put(REDBOT_PIN_RANGE_TRIGGER, true);
    busy_wait_us_32(10);
    gpio_put(REDBOT_PIN_RANGE_TRIGGER, false);

    uint32_t elapsed_us;
    if (!wait_for_echo_level(true, &elapsed_us)) {
        printf("RANGE  ERROR: no echo pulse; check 5 V, TRIG, and ECHO\n");
        return;
    }
    if (!wait_for_echo_level(false, &elapsed_us)) {
        printf("RANGE  no target (echo longer than %d us)\n", RANGE_TIMEOUT_US);
        return;
    }
    uint32_t distance_mm;
    if (hcsr04_pulse_to_distance_mm(elapsed_us, &distance_mm)) {
        printf("RANGE  %lu mm\n", (unsigned long)distance_mm);
    } else {
        printf("RANGE  outside 20-4000 mm (echo %lu us)\n",
               (unsigned long)elapsed_us);
    }
}

static bool imu_read_registers(uint8_t reg, uint8_t *data, size_t length) {
    return i2c_write_timeout_us(
               i2c1, IMU_ADDRESS, &reg, 1, true, IMU_TIMEOUT_US
           ) == 1 &&
           i2c_read_timeout_us(
               i2c1, IMU_ADDRESS, data, length, false, IMU_TIMEOUT_US
           ) == (int)length;
}

static bool imu_write_register(uint8_t reg, uint8_t value) {
    const uint8_t data[] = {reg, value};
    return i2c_write_timeout_us(
        i2c1, IMU_ADDRESS, data, sizeof(data), false, IMU_TIMEOUT_US
    ) == (int)sizeof(data);
}

static void report_imu(void) {
    static const mpu6050_bus_t bus = {imu_read_registers, imu_write_register};
    static bool ready;
    if (!ready) {
        uint8_t identity;
        if (!imu_read_registers(IMU_WHO_AM_I, &identity, 1)) {
            printf("IMU    ERROR: no I2C response at 0x%02x; "
                   "check power, SDA, SCL, and AD0\n", IMU_ADDRESS);
            return;
        }
        ready = mpu6050_initialize(&bus);
        if (ready) {
            printf("IMU    initialized (WHO_AM_I 0x%02x)\n", identity);
        } else {
            printf("IMU    ERROR: initialization failed "
                   "(WHO_AM_I 0x%02x, expected 0x68)\n", identity);
        }
        // The first sample waits for the next report so the sensor can settle.
        return;
    }

    mpu6050_sample_t sample;
    if (!mpu6050_read(&bus, &sample)) {
        printf("IMU    ERROR: sample read failed; reinitializing\n");
        ready = false;
        return;
    }
    const float x = (float)sample.accel[0] / ACCEL_COUNTS_PER_G;
    const float y = (float)sample.accel[1] / ACCEL_COUNTS_PER_G;
    const float z = (float)sample.accel[2] / ACCEL_COUNTS_PER_G;
    printf("IMU    accel %.2f %.2f %.2f g (total %.2f, expect ~1 at rest); "
           "gyro %.1f %.1f %.1f deg/s\n",
           (double)x, (double)y, (double)z,
           (double)sqrtf(x * x + y * y + z * z),
           (double)((float)sample.gyro[0] / GYRO_COUNTS_PER_DEG_S),
           (double)((float)sample.gyro[1] / GYRO_COUNTS_PER_DEG_S),
           (double)((float)sample.gyro[2] / GYRO_COUNTS_PER_DEG_S));
}

static bool sht41_write(uint8_t command) {
    return i2c_write_timeout_us(
        i2c1, SHT41_ADDRESS, &command, 1, false, IMU_TIMEOUT_US
    ) == 1;
}

static bool sht41_read(uint8_t *data, size_t length) {
    return i2c_read_timeout_us(
        i2c1, SHT41_ADDRESS, data, length, false, IMU_TIMEOUT_US
    ) == (int)length;
}

static void report_environment(void) {
    static const sht4x_bus_t bus = {sht41_write, sht41_read, sleep_ms};
    sht4x_sample_t sample;
    if (!sht4x_read(&bus, &sample)) {
        printf("SHT41  ERROR: no valid reading at 0x%02x; "
               "check power, SDA, and SCL\n", SHT41_ADDRESS);
        return;
    }
    printf("SHT41  %.1f C, %.1f %%RH\n",
           -45.0 + 175.0 * sample.temperature_raw / 65535.0,
           fmin(fmax(-6.0 + 125.0 * sample.humidity_raw / 65535.0, 0.0), 100.0));
}

static bool ina260_read_register(uint8_t reg, uint8_t *data, size_t length) {
    return i2c_write_timeout_us(
               i2c1, INA260_ADDRESS, &reg, 1, true, IMU_TIMEOUT_US
           ) == 1 &&
           i2c_read_timeout_us(
               i2c1, INA260_ADDRESS, data, length, false, IMU_TIMEOUT_US
           ) == (int)length;
}

static bool ina260_write_register(uint8_t reg, uint16_t value) {
    const uint8_t data[] = {reg, (uint8_t)(value >> 8), (uint8_t)value};
    return i2c_write_timeout_us(
        i2c1, INA260_ADDRESS, data, sizeof(data), false, IMU_TIMEOUT_US
    ) == (int)sizeof(data);
}

static void report_power(void) {
    static const ina260_bus_t bus = {ina260_read_register, ina260_write_register};
    static bool ready;
    if (!ready) {
        ready = ina260_initialize(&bus);
        if (ready) {
            printf("INA260 initialized\n");
        } else {
            printf("INA260 ERROR: not identified at 0x%02x; "
                   "check power, SDA, SCL, A0, and A1\n", INA260_ADDRESS);
        }
        // The first average is not complete until the next report.
        return;
    }
    ina260_sample_t sample;
    if (!ina260_read(&bus, &sample)) {
        printf("INA260 ERROR: sample read failed; reinitializing\n");
        ready = false;
        return;
    }
    printf("INA260 %.2f V, %.3f A\n",
           sample.voltage_raw * 0.00125, sample.current_raw * 0.00125);
}

static bool mcp23017_read_register(uint8_t reg, uint8_t *value) {
    return i2c_write_timeout_us(
               i2c1, MCP23017_ADDRESS, &reg, 1, true, IMU_TIMEOUT_US
           ) == 1 &&
           i2c_read_timeout_us(
               i2c1, MCP23017_ADDRESS, value, 1, false, IMU_TIMEOUT_US
           ) == 1;
}

static bool mcp23017_write_register(uint8_t reg, uint8_t value) {
    const uint8_t data[] = {reg, value};
    return i2c_write_timeout_us(
        i2c1, MCP23017_ADDRESS, data, sizeof(data), false, IMU_TIMEOUT_US
    ) == (int)sizeof(data);
}

static void report_drop_off(void) {
    static const mcp23017_bus_t bus = {
        mcp23017_read_register, mcp23017_write_register
    };
    static bool ready;
    if (!ready) {
        ready = mcp23017_initialize(&bus);
        if (!ready) {
            printf("CLIFF  ERROR: no I2C response at 0x%02x; "
                   "check power, SDA, SCL, A0, A1, and A2\n",
                   MCP23017_ADDRESS);
            return;
        }
        printf("CLIFF  initialized; sensors at 0x%02x\n", MCP23017_ADDRESS);
    }
    uint8_t drop_mask;
    if (!mcp23017_read(&bus, &drop_mask)) {
        printf("CLIFF  ERROR: sample read failed; reinitializing\n");
        ready = false;
        return;
    }
    printf("CLIFF  left=%s center=%s right=%s\n",
           (drop_mask & 0x01U) != 0U ? "DROP" : "floor",
           (drop_mask & 0x02U) != 0U ? "DROP" : "floor",
           (drop_mask & 0x04U) != 0U ? "DROP" : "floor");
}

static void report_encoders(void) {
    printf("ENCODER left %ld, right %ld counts\n",
           (long)quadrature_encoder_read(&left_encoder),
           (long)quadrature_encoder_read(&right_encoder));
}

static void initialize_sensors(void) {
    quadrature_encoder_init(&left_encoder, pio0,
                            REDBOT_PIN_ENCODER_LEFT_A, REDBOT_PIN_ENCODER_LEFT_B);
    quadrature_encoder_init(&right_encoder, pio1,
                            REDBOT_PIN_ENCODER_RIGHT_A, REDBOT_PIN_ENCODER_RIGHT_B);
    initialize_output(REDBOT_PIN_RANGE_TRIGGER);
    gpio_init(REDBOT_PIN_RANGE_ECHO);
    gpio_set_dir(REDBOT_PIN_RANGE_ECHO, GPIO_IN);
    gpio_pull_down(REDBOT_PIN_RANGE_ECHO);

    i2c_init(i2c1, 100000);
    gpio_set_function(REDBOT_PIN_IMU_SDA, GPIO_FUNC_I2C);
    gpio_set_function(REDBOT_PIN_IMU_SCL, GPIO_FUNC_I2C);
    gpio_pull_up(REDBOT_PIN_IMU_SDA);
    gpio_pull_up(REDBOT_PIN_IMU_SCL);
}

int main(void) {
    initialize_motors();
    for (size_t i = 0; i < COUNT_OF_ARRAY(leds); ++i) {
        initialize_output(leds[i].pin);
    }
    // stdio_init_all() would claim GP0/GP1, which are an LED and a bumper.
    stdio_uart_init_full(
        uart0, DEBUG_BAUD, REDBOT_PIN_DEBUG_TX, REDBOT_PIN_DEBUG_RX
    );
    printf("\nRedBot hardware check\n");

    initialize_sensors();
    initialize_input(&button);
    initialize_input(&front_bumper);
    initialize_input(&rear_bumper);
    run_led_sequence();
    printf("MOTOR  idle; press the button to run the motor sequence\n");

    uint32_t last_report_ms = now_ms();
    for (;;) {
        if (poll_button_press()) {
            run_motor_sequence();
        }
        if (now_ms() - last_report_ms >= SENSOR_REPORT_INTERVAL_MS) {
            last_report_ms = now_ms();
            report_range();
            report_imu();
            report_environment();
            report_power();
            report_drop_off();
            report_encoders();
        }
        sleep_ms(1);
    }
}
