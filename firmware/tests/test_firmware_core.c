#include "hcsr04.h"
#include "ina260.h"
#include "mcp23017.h"
#include "mpu6050.h"
#include "redbot/bench_protocol.h"
#include "redbot/drop_off_guard.h"
#include "redbot/hbridge.h"
#include "redbot/obstacle_guard.h"
#include "redbot/packet_protocol.h"
#include "redbot/pid.h"
#include "redbot/watchdog.h"
#include "sht4x.h"

#include <assert.h>
#include <math.h>
#include <stddef.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

static void test_hbridge_mapping(void) {
    redbot_hbridge_output_t output;

    assert(redbot_hbridge_map_command(0.5f, &output));
    assert(output.input_a);
    assert(!output.input_b);
    assert(output.pwm_duty == 0.5f);

    assert(redbot_hbridge_map_command(-0.25f, &output));
    assert(!output.input_a);
    assert(output.input_b);
    assert(output.pwm_duty == 0.25f);

    assert(redbot_hbridge_map_command(0.0f, &output));
    assert(!output.input_a);
    assert(!output.input_b);
    assert(output.pwm_duty == 0.0f);

    assert(!redbot_hbridge_map_command(1.01f, &output));
    assert(!redbot_hbridge_map_command(NAN, &output));
    assert(!redbot_hbridge_map_command(0.0f, NULL));
}

static void test_wheel_target_normalization(void) {
    float command = 42.0f;

    assert(redbot_hbridge_normalize_wheel_target(2.5f, 5.0f, &command));
    assert(command == 0.5f);
    assert(redbot_hbridge_normalize_wheel_target(-2.5f, 5.0f, &command));
    assert(command == -0.5f);
    assert(redbot_hbridge_normalize_wheel_target(8.0f, 5.0f, &command));
    assert(command == 1.0f);
    assert(redbot_hbridge_normalize_wheel_target(-8.0f, 5.0f, &command));
    assert(command == -1.0f);

    command = 42.0f;
    assert(!redbot_hbridge_normalize_wheel_target(NAN, 5.0f, &command));
    assert(!redbot_hbridge_normalize_wheel_target(1.0f, 0.0f, &command));
    assert(!redbot_hbridge_normalize_wheel_target(1.0f, 5.0f, NULL));
    assert(command == 42.0f);
}

// Verifies: SAF-006
static void test_obstacle_guard_profile_and_hysteresis(void) {
    redbot_obstacle_guard_t guard;
    assert(redbot_obstacle_guard_init(&guard, 100U, 50U, 75U, 300U));
    float left = -9.0f;
    float right = -9.0f;

    assert(redbot_obstacle_guard_apply(
        &guard, 1.0f, 1.0f, true, 100U, 0U, &left, &right
    ));
    assert(left == 1.0f && right == 1.0f);

    assert(redbot_obstacle_guard_apply(
        &guard, 1.0f, 0.5f, true, 80U, 100U, &left, &right
    ));
    assert(fabsf(left - 0.6f) < 0.0001f);
    assert(fabsf(right - 0.3f) < 0.0001f);

    assert(redbot_obstacle_guard_apply(
        &guard, 1.0f, 1.0f, true, 50U, 100U, &left, &right
    ));
    assert(left == 0.0f && right == 0.0f);
    assert(redbot_obstacle_guard_apply(
        &guard, 1.0f, 1.0f, true, 60U, 100U, &left, &right
    ));
    assert(left == 0.0f && right == 0.0f);
    assert(redbot_obstacle_guard_apply(
        &guard, 1.0f, 1.0f, true, 75U, 100U, &left, &right
    ));
    assert(left == 0.5f && right == 0.5f);

    assert(redbot_obstacle_guard_apply(
        &guard, 1.0f, 1.0f, true, 100U, 301U, &left, &right
    ));
    assert(left == 0.0f && right == 0.0f);
    assert(redbot_obstacle_guard_apply(
        &guard, -0.5f, 1.0f, false, 100U, 0U, &left, &right
    ));
    assert(left == -0.5f && right == 0.0f);
    assert(redbot_obstacle_guard_apply(
        &guard, 1.0f, 1.0f, true, 75U, 0U, &left, &right
    ));
    assert(left == 0.5f && right == 0.5f);
}

static void test_obstacle_guard_rejects_invalid_input(void) {
    redbot_obstacle_guard_t guard;
    assert(!redbot_obstacle_guard_init(&guard, 100U, 75U, 50U, 300U));
    assert(!redbot_obstacle_guard_init(&guard, 100U, 50U, 75U, 0U));
    assert(redbot_obstacle_guard_init(&guard, 100U, 50U, 75U, 300U));

    float left = 2.0f;
    float right = 3.0f;
    assert(!redbot_obstacle_guard_apply(
        &guard, NAN, 0.0f, true, 100U, 0U, &left, &right
    ));
    assert(left == 2.0f && right == 3.0f);
    assert(!redbot_obstacle_guard_apply(
        &guard, 1.0f, 0.0f, true, 100U, 0U, NULL, &right
    ));
}

static redbot_drop_off_sample_t drop_off_sample(
    bool valid,
    uint8_t drop_mask,
    uint32_t sample_age_ms
) {
    const redbot_drop_off_sample_t sample = {
        .valid = valid,
        .drop_mask = drop_mask,
        .sample_age_ms = sample_age_ms,
    };
    return sample;
}

// Verifies: SAF-013
static void test_drop_off_guard_blocks_forward_until_clear(void) {
    redbot_drop_off_guard_t guard;
    assert(!redbot_drop_off_guard_init(&guard, 0U, 250U));
    assert(!redbot_drop_off_guard_init(&guard, 500U, 0U));
    assert(redbot_drop_off_guard_init(&guard, 500U, 250U));
    float left = -9.0f;
    float right = -9.0f;
    assert(redbot_drop_off_guard_blocked(&guard));

    // Valid, clear samples must persist for clear_ms before forward resumes.
    redbot_drop_off_sample_t sample = drop_off_sample(true, 0U, 0U);
    assert(redbot_drop_off_guard_apply(
        &guard, 1.0f, 2.0f, &sample, 1000U, &left, &right
    ));
    assert(left == 0.0f && right == 0.0f);
    sample = drop_off_sample(true, 0U, 100U);
    assert(redbot_drop_off_guard_apply(
        &guard, 1.0f, 2.0f, &sample, 1249U, &left, &right
    ));
    assert(left == 0.0f && right == 0.0f);
    sample = drop_off_sample(true, 0U, 0U);
    assert(redbot_drop_off_guard_apply(
        &guard, 1.0f, 2.0f, &sample, 1250U, &left, &right
    ));
    assert(left == 1.0f && right == 2.0f);

    // Reverse stays available during a drop or invalid reading.
    sample = drop_off_sample(true, 0x02U, 0U);
    assert(redbot_drop_off_guard_apply(
        &guard, 1.0f, -1.0f, &sample, 1260U, &left, &right
    ));
    assert(left == 0.0f && right == -1.0f);
    sample = drop_off_sample(false, 0U, 0U);
    assert(redbot_drop_off_guard_apply(
        &guard, 1.0f, 1.0f, &sample, 1270U, &left, &right
    ));
    assert(left == 0.0f && right == 0.0f);

    // Releasing the forward request and holding a clear floor for clear_ms
    // resumes forward motion.
    sample = drop_off_sample(true, 0U, 0U);
    assert(redbot_drop_off_guard_apply(
        &guard, 0.0f, 0.0f, &sample, 1280U, &left, &right
    ));
    assert(left == 0.0f && right == 0.0f);
    assert(redbot_drop_off_guard_apply(
        &guard, 1.0f, 1.0f, &sample, 1300U, &left, &right
    ));
    assert(left == 0.0f && right == 0.0f);
    assert(redbot_drop_off_guard_apply(
        &guard, 1.0f, 1.0f, &sample, 1530U, &left, &right
    ));
    assert(left == 1.0f && right == 1.0f);

    // An old or out-of-mask sample blocks forward motion again.
    sample = drop_off_sample(true, 0U, 501U);
    assert(redbot_drop_off_guard_apply(
        &guard, 1.0f, 1.0f, &sample, 1540U, &left, &right
    ));
    assert(left == 0.0f && right == 0.0f);
    sample = drop_off_sample(true, 0x08U, 0U);
    assert(redbot_drop_off_guard_apply(
        &guard, 1.0f, 1.0f, &sample, 1550U, &left, &right
    ));
    assert(left == 0.0f && right == 0.0f);
}

// Verifies: SAF-015
static void test_drop_off_guard_latches_until_request_released(void) {
    redbot_drop_off_guard_t guard;
    assert(redbot_drop_off_guard_init(&guard, 500U, 250U));
    float left = 0.0f;
    float right = 0.0f;
    redbot_drop_off_sample_t clear = drop_off_sample(true, 0U, 0U);

    // Clear the initial state, then a detected edge latches forward off.
    assert(redbot_drop_off_guard_apply(
        &guard, 1.0f, 1.0f, &clear, 1000U, &left, &right
    ));
    assert(redbot_drop_off_guard_apply(
        &guard, 1.0f, 1.0f, &clear, 1250U, &left, &right
    ));
    assert(left == 1.0f && right == 1.0f);
    assert(!redbot_drop_off_guard_blocked(&guard));

    // Edge detected; reverse remains possible to back away.
    const redbot_drop_off_sample_t edge = drop_off_sample(true, 0x01U, 0U);
    assert(redbot_drop_off_guard_apply(
        &guard, 1.0f, 1.0f, &edge, 1300U, &left, &right
    ));
    assert(left == 0.0f && right == 0.0f);
    assert(redbot_drop_off_guard_blocked(&guard));
    assert(redbot_drop_off_guard_apply(
        &guard, 1.0f, -1.0f, &edge, 1310U, &left, &right
    ));
    assert(left == 0.0f && right == -1.0f);

    // Once the floor is clear, forward stays latched while the command is still
    // held, so a robot at the edge cannot immediately drive over it again.
    assert(redbot_drop_off_guard_apply(
        &guard, 1.0f, 1.0f, &clear, 1400U, &left, &right
    ));
    assert(left == 0.0f && right == 0.0f);
    assert(redbot_drop_off_guard_apply(
        &guard, 1.0f, 1.0f, &clear, 1700U, &left, &right
    ));
    assert(left == 0.0f && right == 0.0f);
    assert(redbot_drop_off_guard_blocked(&guard));

    // Releasing the request (zero or reverse) clears the latch after clear_ms.
    assert(redbot_drop_off_guard_apply(
        &guard, 0.0f, 0.0f, &clear, 1800U, &left, &right
    ));
    assert(left == 0.0f && right == 0.0f);
    assert(redbot_drop_off_guard_apply(
        &guard, 1.0f, 1.0f, &clear, 1949U, &left, &right
    ));
    assert(left == 0.0f && right == 0.0f);
    assert(redbot_drop_off_guard_apply(
        &guard, 1.0f, 1.0f, &clear, 2049U, &left, &right
    ));
    assert(left == 0.0f && right == 0.0f);
    assert(redbot_drop_off_guard_apply(
        &guard, 1.0f, 1.0f, &clear, 2050U, &left, &right
    ));
    assert(left == 1.0f && right == 1.0f);
    assert(!redbot_drop_off_guard_blocked(&guard));

    // A fresh drop re-latches even if the old forward request was still held.
    const redbot_drop_off_sample_t right_edge = drop_off_sample(true, 0x04U, 0U);
    assert(redbot_drop_off_guard_apply(
        &guard, 1.0f, 1.0f, &right_edge, 3000U, &left, &right
    ));
    assert(left == 0.0f && right == 0.0f);
    assert(redbot_drop_off_guard_apply(
        &guard, 1.0f, 1.0f, &clear, 3100U, &left, &right
    ));
    assert(left == 0.0f && right == 0.0f);
    assert(redbot_drop_off_guard_blocked(&guard));
}

static void test_drop_off_guard_rejects_invalid_input(void) {
    redbot_drop_off_guard_t guard;
    assert(redbot_drop_off_guard_init(&guard, 500U, 250U));
    const redbot_drop_off_sample_t sample = drop_off_sample(true, 0U, 0U);
    float left = 2.0f;
    float right = 3.0f;
    assert(!redbot_drop_off_guard_apply(
        &guard, NAN, 0.0f, &sample, 0U, &left, &right
    ));
    assert(left == 2.0f && right == 3.0f);
    assert(!redbot_drop_off_guard_apply(
        &guard, 1.0f, 0.0f, &sample, 0U, NULL, &right
    ));
    assert(!redbot_drop_off_guard_apply(
        &guard, 1.0f, 0.0f, NULL, 0U, &left, &right
    ));
    assert(!redbot_drop_off_guard_blocked(NULL));
}

static uint8_t mcp23017_registers[0x20];
static int mcp23017_fail_read;

static bool fake_mcp23017_read(uint8_t reg, uint8_t *value) {
    if (--mcp23017_fail_read == 0) {
        return false;
    }
    *value = mcp23017_registers[reg];
    return true;
}

static bool fake_mcp23017_write(uint8_t reg, uint8_t value) {
    mcp23017_registers[reg] = value;
    return true;
}

static void test_mcp23017_initialization_and_reads(void) {
    const mcp23017_bus_t bus = {fake_mcp23017_read, fake_mcp23017_write};
    memset(mcp23017_registers, 0, sizeof(mcp23017_registers));
    mcp23017_fail_read = 99;
    assert(mcp23017_initialize(&bus));
    assert(mcp23017_registers[0x00] == 0xff);
    assert(mcp23017_registers[0x02] == 0x00);
    assert(mcp23017_registers[0x0a] == 0x00);
    assert(mcp23017_registers[0x0c] == 0x07);

    uint8_t mask = 0;
    mcp23017_registers[0x12] = 0xfd;
    assert(mcp23017_read(&bus, &mask));
    assert(mask == 0x05U);
    mcp23017_registers[0x12] = 0xff;
    assert(mcp23017_read(&bus, &mask));
    assert(mask == 0x07U);

    // A reset expander reports default registers and must be reinitialized.
    mcp23017_registers[0x0c] = 0x00;
    assert(!mcp23017_read(&bus, &mask));
    mcp23017_registers[0x0c] = 0x07;
    mcp23017_registers[0x00] = 0x00;
    assert(!mcp23017_read(&bus, &mask));

    for (int failure = 1; failure <= 3; ++failure) {
        mcp23017_fail_read = failure;
        assert(!mcp23017_read(&bus, &mask));
    }
    mcp23017_fail_read = 99;
    assert(!mcp23017_read(NULL, &mask));
    assert(!mcp23017_read(&bus, NULL));
}

// Verifies: TEL-005, TEL-006
static void test_drop_off_packet(void) {
    const redbot_bench_sensors_t sensors = {
        .drop_off_status = REDBOT_BENCH_DROP_OFF_OK,
        .drop_off_mask = 0x05U,
    };
    const uint8_t expected[] = {0, 0x05};
    redbot_packet_t packet;
    assert(redbot_bench_drop_off_packet(&sensors, 7, &packet));
    assert(packet.message_type == REDBOT_BENCH_TEL_DROP_OFF);
    assert(packet.sequence == 7 && packet.payload_length == sizeof(expected));
    assert(memcmp(packet.payload, expected, sizeof(expected)) == 0);

    const redbot_bench_sensors_t fault = {
        .drop_off_status = REDBOT_BENCH_DROP_OFF_ERROR,
        .drop_off_mask = 0U,
    };
    assert(redbot_bench_drop_off_packet(&fault, 8, &packet));
    assert(packet.payload[0] == 1U && packet.payload[1] == 0U);

    redbot_bench_sensors_t invalid = sensors;
    invalid.drop_off_status = 2U;
    assert(!redbot_bench_drop_off_packet(&invalid, 9, &packet));
    invalid = sensors;
    invalid.drop_off_mask = 0x08U;
    assert(!redbot_bench_drop_off_packet(&invalid, 9, &packet));
    invalid = fault;
    invalid.drop_off_mask = 0x01U;
    assert(!redbot_bench_drop_off_packet(&invalid, 9, &packet));
    assert(!redbot_bench_drop_off_packet(NULL, 0, &packet));
    assert(!redbot_bench_drop_off_packet(&sensors, 0, NULL));
}

static void test_hcsr04_pulse_conversion_and_range(void) {
    uint32_t distance_mm = 999U;

    assert(hcsr04_pulse_to_distance_mm(1000U, &distance_mm));
    assert(distance_mm == 171U);
    assert(hcsr04_pulse_to_distance_mm(117U, &distance_mm));
    assert(distance_mm == 20U);
    assert(hcsr04_pulse_to_distance_mm(23300U, &distance_mm));
    assert(distance_mm == 3995U);

    distance_mm = 999U;
    assert(!hcsr04_pulse_to_distance_mm(0U, &distance_mm));
    assert(!hcsr04_pulse_to_distance_mm(100U, &distance_mm));
    assert(!hcsr04_pulse_to_distance_mm(30000U, &distance_mm));
    assert(!hcsr04_pulse_to_distance_mm(1000U, NULL));
    assert(distance_mm == 999U);
}

static uint8_t imu_registers[256];
static int imu_operation;
static int imu_fail_operation;

static bool fake_imu_read(uint8_t reg, uint8_t *data, size_t length) {
    if (++imu_operation == imu_fail_operation) {
        return false;
    }
    memcpy(data, &imu_registers[reg], length);
    return true;
}

static bool fake_imu_write(uint8_t reg, uint8_t value) {
    if (++imu_operation == imu_fail_operation) {
        return false;
    }
    imu_registers[reg] = value;
    return true;
}

static void test_mpu6050_initialization_and_samples(void) {
    const mpu6050_bus_t bus = {fake_imu_read, fake_imu_write};
    memset(imu_registers, 0xff, sizeof(imu_registers));
    imu_registers[0x75] = 0x68;
    imu_operation = 0;
    imu_fail_operation = 0;
    assert(mpu6050_initialize(&bus));
    assert(imu_registers[0x6b] == 0x01);
    assert(imu_registers[0x1b] == 0x00);
    assert(imu_registers[0x1c] == 0x00);

    const uint8_t sample_bytes[] = {
        0x40, 0x00, 0x80, 0x00, 0xff, 0xff,
        0x12, 0x34,
        0x7f, 0xff, 0x00, 0x83, 0xff, 0x7d,
    };
    memcpy(&imu_registers[0x3b], sample_bytes, sizeof(sample_bytes));
    mpu6050_sample_t sample;
    assert(mpu6050_read(&bus, &sample));
    assert(sample.accel[0] == 16384);
    assert(sample.accel[1] == -32768);
    assert(sample.accel[2] == -1);
    assert(sample.gyro[0] == 32767);
    assert(sample.gyro[1] == 131);
    assert(sample.gyro[2] == -131);

    imu_registers[0x75] = 0x70;
    imu_operation = 0;
    assert(!mpu6050_initialize(&bus));
    assert(imu_operation == 1);
    imu_registers[0x75] = 0x68;
    for (int failure = 1; failure <= 4; ++failure) {
        imu_operation = 0;
        imu_fail_operation = failure;
        assert(!mpu6050_initialize(&bus));
    }
    imu_operation = 0;
    imu_fail_operation = 1;
    assert(!mpu6050_read(&bus, &sample));
    assert(sample.accel[0] == 16384);
}

static void test_imu_packet(void) {
    const mpu6050_sample_t sample = {
        .accel = {16384, -32768, -1},
        .gyro = {32767, 131, -131},
    };
    const uint8_t expected[] = {
        0, 0x00, 0x40, 0x00, 0x80, 0xff, 0xff,
        0xff, 0x7f, 0x83, 0x00, 0x7d, 0xff,
    };
    redbot_packet_t packet;
    assert(redbot_bench_imu_packet(&sample, 7, &packet));
    assert(packet.message_type == REDBOT_BENCH_TEL_IMU);
    assert(packet.sequence == 7 && packet.payload_length == sizeof(expected));
    assert(memcmp(packet.payload, expected, sizeof(expected)) == 0);
    assert(redbot_bench_imu_packet(NULL, 8, &packet));
    assert(packet.payload[0] == 1);
    for (size_t i = 1; i < packet.payload_length; ++i) {
        assert(packet.payload[i] == 0);
    }
    assert(!redbot_bench_imu_packet(&sample, 0, NULL));
}

static uint8_t sht4x_response[6];
static uint8_t sht4x_command;
static uint32_t sht4x_waited_ms;
static bool sht4x_write_ok;
static bool sht4x_read_ok;

static bool fake_sht4x_write(uint8_t command) {
    sht4x_command = command;
    return sht4x_write_ok;
}

static bool fake_sht4x_read(uint8_t *data, size_t length) {
    assert(length == sizeof(sht4x_response));
    assert(sht4x_waited_ms >= 10U);
    memcpy(data, sht4x_response, length);
    return sht4x_read_ok;
}

static void fake_sht4x_delay(uint32_t duration_ms) {
    sht4x_waited_ms += duration_ms;
}

static void test_sht4x_samples_and_errors(void) {
    const sht4x_bus_t bus = {fake_sht4x_write, fake_sht4x_read, fake_sht4x_delay};
    const uint8_t response[] = {0xbe, 0xef, 0x92, 0x00, 0x00, 0x81};
    memcpy(sht4x_response, response, sizeof(response));
    sht4x_write_ok = true;
    sht4x_read_ok = true;
    sht4x_sample_t sample = {0};
    assert(sht4x_read(&bus, &sample));
    assert(sht4x_command == 0xfd);
    assert(sample.temperature_raw == 0xbeef && sample.humidity_raw == 0);

    for (size_t i = 0; i < sizeof(response); ++i) {
        sht4x_response[i] ^= 1U;
        assert(!sht4x_read(&bus, &sample));
        sht4x_response[i] ^= 1U;
    }
    sht4x_read_ok = false;
    assert(!sht4x_read(&bus, &sample));
    sht4x_read_ok = true;
    sht4x_write_ok = false;
    assert(!sht4x_read(&bus, &sample));
    assert(!sht4x_read(NULL, &sample));
    assert(!sht4x_read(&bus, NULL));
    assert(sample.temperature_raw == 0xbeef);
}

static void test_environment_packet(void) {
    const sht4x_sample_t sample = {.temperature_raw = 0x6789, .humidity_raw = 0xabcd};
    const uint8_t expected[] = {0, 0x89, 0x67, 0xcd, 0xab};
    const uint8_t error[] = {1, 0, 0, 0, 0};
    redbot_packet_t packet;
    assert(redbot_bench_environment_packet(&sample, 7, &packet));
    assert(packet.message_type == REDBOT_BENCH_TEL_ENVIRONMENT);
    assert(packet.sequence == 7 && packet.payload_length == sizeof(expected));
    assert(memcmp(packet.payload, expected, sizeof(expected)) == 0);
    assert(redbot_bench_environment_packet(NULL, 8, &packet));
    assert(packet.payload_length == sizeof(error));
    assert(memcmp(packet.payload, error, sizeof(error)) == 0);
    assert(!redbot_bench_environment_packet(&sample, 0, NULL));
}

static uint16_t ina260_registers[256];
static int ina260_operation;
static int ina260_fail_operation;

static bool fake_ina260_read(uint8_t reg, uint8_t *data, size_t length) {
    assert(length == 2U);
    if (++ina260_operation == ina260_fail_operation) {
        return false;
    }
    data[0] = (uint8_t)(ina260_registers[reg] >> 8);
    data[1] = (uint8_t)ina260_registers[reg];
    return true;
}

static bool fake_ina260_write(uint8_t reg, uint16_t value) {
    if (++ina260_operation == ina260_fail_operation) {
        return false;
    }
    ina260_registers[reg] = value;
    return true;
}

// Verifies: TEL-001, TEL-002
static void test_ina260_initialization_and_samples(void) {
    const ina260_bus_t bus = {fake_ina260_read, fake_ina260_write};
    ina260_registers[0x00] = 0x6127;
    ina260_registers[0xfe] = 0x5449;
    ina260_registers[0xff] = 0x2270;
    ina260_fail_operation = 0;
    ina260_sample_t sample = {0};
    assert(!ina260_read(&bus, &sample));
    assert(ina260_initialize(&bus));
    assert(ina260_registers[0x00] == 0x6727);

    ina260_registers[0x01] = 0xfe70;
    ina260_registers[0x02] = 0x1720;
    assert(ina260_read(&bus, &sample));
    assert(sample.voltage_raw == 5920U && sample.current_raw == -400);

    for (int operation = 1; operation <= 3; ++operation) {
        ina260_operation = 0;
        ina260_fail_operation = operation;
        assert(!ina260_initialize(&bus));
        ina260_operation = 0;
        assert(!ina260_read(&bus, &sample));
    }
    ina260_fail_operation = 0;
    assert(sample.voltage_raw == 5920U && sample.current_raw == -400);

    ina260_registers[0x00] = 0x6127;
    assert(!ina260_read(&bus, &sample));
    ina260_registers[0xff] = 0x2260;
    assert(!ina260_initialize(&bus));
    ina260_registers[0xff] = 0x2270;
    ina260_registers[0xfe] = 0;
    assert(!ina260_initialize(&bus));
    assert(!ina260_initialize(NULL));
    assert(!ina260_read(NULL, &sample));
    assert(!ina260_read(&bus, NULL));
}

// Verifies: TEL-001, TEL-002
static void test_power_packet(void) {
    const ina260_sample_t sample = {.voltage_raw = 0x89ab, .current_raw = -2};
    const uint8_t expected[] = {0, 0xab, 0x89, 0xfe, 0xff};
    const uint8_t error[] = {1, 0, 0, 0, 0};
    redbot_packet_t packet;
    assert(redbot_bench_power_packet(&sample, 7, &packet));
    assert(packet.message_type == REDBOT_BENCH_TEL_POWER);
    assert(packet.sequence == 7 && packet.payload_length == sizeof(expected));
    assert(memcmp(packet.payload, expected, sizeof(expected)) == 0);
    assert(redbot_bench_power_packet(NULL, 8, &packet));
    assert(packet.payload_length == sizeof(error));
    assert(memcmp(packet.payload, error, sizeof(error)) == 0);
    assert(!redbot_bench_power_packet(&sample, 0, NULL));
}

// Verifies: TEL-003
static void test_odom_packet(void) {
    const uint8_t expected[] = {
        0xef, 0xcd, 0xab, 0x89, 0x04, 0x03, 0x02, 0x01, 0xfe, 0xff, 0xff, 0xff,
    };
    redbot_packet_t packet;
    const redbot_bench_odometry_t sample = {
        .sampled_at_us = 0x89abcdefU,
        .left_count = 0x01020304,
        .right_count = -2,
    };
    assert(redbot_bench_odom_packet(&sample, 7, &packet));
    assert(packet.message_type == REDBOT_BENCH_TEL_ODOM_RAW);
    assert(packet.sequence == 7 && packet.payload_length == sizeof(expected));
    assert(memcmp(packet.payload, expected, sizeof(expected)) == 0);
    assert(!redbot_bench_odom_packet(NULL, 0, &packet));
    assert(!redbot_bench_odom_packet(&sample, 0, NULL));
}

// Verifies: SAF-001
static void test_watchdog_expiry_and_rollover(void) {
    redbot_watchdog_t watchdog;
    bool expired;

    assert(redbot_watchdog_init(&watchdog, 300));
    assert(redbot_watchdog_expired(&watchdog, 1000, &expired));
    assert(expired);

    assert(redbot_watchdog_refresh(&watchdog, 1000));
    assert(redbot_watchdog_expired(&watchdog, 1299, &expired));
    assert(!expired);
    assert(redbot_watchdog_expired(&watchdog, 1300, &expired));
    assert(expired);

    assert(redbot_watchdog_refresh(&watchdog, UINT32_MAX - 100));
    assert(redbot_watchdog_expired(&watchdog, 100, &expired));
    assert(!expired);
    assert(redbot_watchdog_expired(&watchdog, 200, &expired));
    assert(expired);

    assert(!redbot_watchdog_refresh(NULL, 0));
    assert(!redbot_watchdog_expired(NULL, 0, &expired));
    assert(!redbot_watchdog_expired(&watchdog, 0, NULL));
}

static void test_watchdog_configuration(void) {
    redbot_watchdog_t watchdog;

    assert(!redbot_watchdog_init(&watchdog, 0));
    assert(!redbot_watchdog_init(NULL, 300));
}

static size_t parse_hex_bytes(
    const char *text,
    uint8_t *bytes,
    size_t capacity
) {
    if (strcmp(text, "-") == 0) {
        return 0U;
    }

    const size_t length = strlen(text);
    assert(length % 2U == 0U);
    assert(length / 2U <= capacity);
    for (size_t index = 0U; index < length / 2U; ++index) {
        char pair[3] = {text[index * 2U], text[index * 2U + 1U], '\0'};
        char *end = NULL;
        const unsigned long value = strtoul(pair, &end, 16);
        assert(end != pair && *end == '\0' && value <= 0xFFU);
        bytes[index] = (uint8_t)value;
    }
    return length / 2U;
}

static const redbot_bench_health_t vector_health = {
    .uptime_ms = 0x00ABCDEFU,
    .free_heap_bytes = 21504U,
    .min_free_heap_bytes = 20480U,
    .rx_invalid_frames = 1U,
    .rx_unsupported = 0x01020304U,
    .stack_free_words = {300U, 150U, 180U, 260U},
    .task_age_ms = {1U, 10U, 95U, 4999U},
};

// Verifies: COM-002
static void test_packet_protocol_shared_vectors(void) {
    FILE *vectors = fopen("protocol/uart_v1_test_vectors.tsv", "r");
    assert(vectors != NULL);

    char line[512];
    size_t vector_count = 0U;
    while (fgets(line, sizeof(line), vectors) != NULL) {
        char *name = strtok(line, "|");
        char *message_type = strtok(NULL, "|");
        char *sequence = strtok(NULL, "|");
        char *payload_hex = strtok(NULL, "|");
        char *frame_hex = strtok(NULL, "|\r\n");
        assert(name != NULL && message_type != NULL && sequence != NULL &&
               payload_hex != NULL && frame_hex != NULL);

        redbot_packet_t packet = {
            .message_type = (uint8_t)strtoul(message_type, NULL, 16),
            .sequence = (uint8_t)strtoul(sequence, NULL, 16),
        };
        packet.payload_length = (uint8_t)parse_hex_bytes(
            payload_hex,
            packet.payload,
            sizeof(packet.payload)
        );

        const redbot_bench_sensors_t sensors = {
            .button = true,
            .rear = true,
            .motor_paused = true,
            .button_count = 3U,
            .range_status = REDBOT_BENCH_RANGE_OK,
            .range_mm = 234U,
        };
        if (strcmp(name, "bench_safety") == 0) {
            assert(redbot_bench_safety_packet(&sensors, 0U, &packet));
        } else if (strcmp(name, "bench_range") == 0) {
            assert(redbot_bench_range_packet(&sensors, 1U, &packet));
        } else if (strcmp(name, "bench_drop_off") == 0) {
            redbot_bench_sensors_t drop_off = sensors;
            drop_off.drop_off_mask = 5U;
            assert(redbot_bench_drop_off_packet(&drop_off, 2U, &packet));
        } else if (strcmp(name, "bench_snapshot") == 0) {
            redbot_bench_sensors_t snapshot = sensors;
            snapshot.button_count = 0x1234U;
            assert(redbot_bench_snapshot_packet(
                &snapshot, 0x12345678U, UINT32_MAX,
                UINT64_C(0x0123456789ABCDEF), 767U, &packet
            ));
        } else if (strcmp(name, "bench_leds") == 0) {
            uint8_t levels[4] = {0};
            const uint8_t expected[] = {255U, 0U, 127U, 64U};
            assert(redbot_bench_read_leds(&packet, levels));
            assert(memcmp(levels, expected, sizeof(expected)) == 0);
        } else if (strcmp(name, "bench_wheel_vel") == 0) {
            float left_rad_s;
            float right_rad_s;
            uint8_t control_mode;
            assert(redbot_bench_read_wheel_targets(
                &packet, &left_rad_s, &right_rad_s, &control_mode
            ));
            assert(left_rad_s == 1.25f);
            assert(right_rad_s == -0.75f);
            assert(control_mode == REDBOT_BENCH_DRIVE_OPEN_LOOP);
        } else if (strcmp(name, "bench_info") == 0) {
            assert(redbot_bench_info_packet(
                REDBOT_BENCH_BOARD_PICO2_W, "v0.2.0-1-g7b20b34", 5U, &packet
            ));
        } else if (strcmp(name, "bench_health") == 0) {
            assert(redbot_bench_health_packet(&vector_health, 6U, &packet));
        }

        uint8_t expected_frame[REDBOT_PACKET_MAX_FRAME_SIZE];
        const size_t expected_length = parse_hex_bytes(
            frame_hex,
            expected_frame,
            sizeof(expected_frame)
        );
        uint8_t encoded[REDBOT_PACKET_MAX_FRAME_SIZE];
        size_t encoded_length = 0U;
        assert(redbot_packet_encode(
            &packet,
            encoded,
            sizeof(encoded),
            &encoded_length
        ));
        assert(encoded_length == expected_length);
        assert(memcmp(encoded, expected_frame, expected_length) == 0);

        redbot_packet_t decoded = {0};
        assert(redbot_packet_decode(encoded, encoded_length, &decoded));
        assert(decoded.message_type == packet.message_type);
        assert(decoded.sequence == packet.sequence);
        assert(decoded.payload_length == packet.payload_length);
        assert(memcmp(decoded.payload, packet.payload, packet.payload_length) == 0);
        ++vector_count;
    }

    assert(fclose(vectors) == 0);
    assert(vector_count == 12U);
}

static void test_bench_snapshot_packet(void) {
    const redbot_bench_sensors_t sensors = {
        .button = true,
        .rear = true,
        .button_count = 0x1234U,
        .range_status = REDBOT_BENCH_RANGE_OK,
        .range_mm = 234U,
    };
    const uint8_t expected[] = {
        0x78U, 0x56U, 0x34U, 0x12U, 0x06U, 0x00U,
        0xEAU, 0x00U, 0xFFU, 0xFFU, 0xFFU, 0xFFU,
        0xEFU, 0xCDU, 0xABU, 0x89U, 0x67U, 0x45U, 0x23U, 0x01U,
        0xFFU, 0x02U, 0x00U, 0x00U,
        0x34U, 0x12U,
    };
    redbot_packet_t packet = {0};
    assert(redbot_bench_snapshot_packet(
        &sensors, 0x12345678U, UINT32_MAX, UINT64_C(0x0123456789ABCDEF), 767U, &packet
    ));
    assert(packet.message_type == REDBOT_BENCH_TEL_SNAPSHOT);
    assert(packet.sequence == 255U);
    assert(packet.payload_length == sizeof(expected));
    assert(memcmp(packet.payload, expected, sizeof(expected)) == 0);

    uint8_t frame[REDBOT_PACKET_MAX_FRAME_SIZE];
    size_t length = 0U;
    redbot_packet_t decoded = {0};
    assert(redbot_packet_encode(&packet, frame, sizeof(frame), &length));
    assert(redbot_packet_decode(frame, length, &decoded));
    assert(decoded.sequence == 255U);
    assert(memcmp(decoded.payload, expected, sizeof(expected)) == 0);
    assert(!redbot_bench_snapshot_packet(NULL, 0U, 0U, 0U, 0U, &packet));
    assert(!redbot_bench_snapshot_packet(&sensors, 0U, 0U, 0U, 0U, NULL));
}

static void test_bench_info_and_health_packets(void) {
    redbot_packet_t packet = {0};
    assert(redbot_bench_info_packet(REDBOT_BENCH_BOARD_PICO2, "v1", 9U, &packet));
    assert(packet.message_type == REDBOT_BENCH_TEL_INFO_ACK);
    assert(packet.sequence == 9U && packet.payload_length == 4U);
    assert(memcmp(packet.payload, "\x01\x01v1", 4U) == 0);

    char version[REDBOT_BENCH_FIRMWARE_VERSION_MAX_LENGTH + 2U];
    memset(version, 'a', sizeof(version) - 1U);
    version[sizeof(version) - 1U] = '\0';
    packet.message_type = 0x7FU;
    assert(!redbot_bench_info_packet(REDBOT_BENCH_BOARD_PICO2, version, 0U, &packet));
    assert(!redbot_bench_info_packet(REDBOT_BENCH_BOARD_PICO2, "", 0U, &packet));
    assert(!redbot_bench_info_packet(REDBOT_BENCH_BOARD_PICO2, "v1 x", 0U, &packet));
    assert(!redbot_bench_info_packet(REDBOT_BENCH_BOARD_PICO2, "v1\x7f", 0U, &packet));
    assert(!redbot_bench_info_packet(3U, "v1", 0U, &packet));
    assert(!redbot_bench_info_packet(REDBOT_BENCH_BOARD_PICO2, NULL, 0U, &packet));
    assert(!redbot_bench_info_packet(REDBOT_BENCH_BOARD_PICO2, "v1", 0U, NULL));
    assert(packet.message_type == 0x7FU);
    version[REDBOT_BENCH_FIRMWARE_VERSION_MAX_LENGTH] = '\0';
    assert(redbot_bench_info_packet(REDBOT_BENCH_BOARD_UNKNOWN, version, 0U, &packet));
    assert(packet.payload_length == 2U + REDBOT_BENCH_FIRMWARE_VERSION_MAX_LENGTH);

    assert(!redbot_bench_health_packet(NULL, 0U, &packet));
    assert(!redbot_bench_health_packet(&vector_health, 0U, NULL));
}

static void test_bench_protocol_rejects_invalid_input(void) {
    redbot_bench_sensors_t sensors = {
        .range_status = REDBOT_BENCH_RANGE_OK,
        .range_mm = 19U,
    };
    redbot_packet_t packet = {.message_type = 0x7FU};
    uint8_t levels[4] = {1U, 2U, 3U, 4U};
    float left_rad_s = 42.0f;
    float right_rad_s = 42.0f;
    uint8_t control_mode = 42U;

    assert(!redbot_bench_read_leds(&packet, levels));
    assert(levels[0] == 1U && levels[3] == 4U);
    assert(!redbot_bench_read_wheel_targets(
        &packet, &left_rad_s, &right_rad_s, &control_mode
    ));
    assert(left_rad_s == 42.0f && right_rad_s == 42.0f && control_mode == 42U);
    assert(!redbot_bench_range_packet(&sensors, 0U, &packet));
    assert(packet.message_type == 0x7FU);
    sensors.range_mm = 4001U;
    assert(!redbot_bench_range_packet(&sensors, 0U, &packet));
    sensors.range_status = 3U;
    assert(!redbot_bench_range_packet(&sensors, 0U, &packet));
    assert(!redbot_bench_safety_packet(NULL, 0U, &packet));
}

static void test_bench_wheel_target_validation(void) {
    redbot_packet_t packet = {
        .message_type = REDBOT_BENCH_CMD_WHEEL_VEL,
        .payload_length = 9U,
        .payload = {0U, 0U, 160U, 63U, 0U, 0U, 64U, 191U,
                    REDBOT_BENCH_DRIVE_OPEN_LOOP},
    };
    float left_rad_s = 0.0f;
    float right_rad_s = 0.0f;
    uint8_t control_mode = REDBOT_BENCH_DRIVE_DISABLED;

    assert(redbot_bench_read_wheel_targets(
        &packet, &left_rad_s, &right_rad_s, &control_mode
    ));
    assert(left_rad_s == 1.25f);
    assert(right_rad_s == -0.75f);
    assert(control_mode == REDBOT_BENCH_DRIVE_OPEN_LOOP);

    packet.payload[8] = 3U;
    assert(!redbot_bench_read_wheel_targets(
        &packet, &left_rad_s, &right_rad_s, &control_mode
    ));
    packet.payload[8] = REDBOT_BENCH_DRIVE_OPEN_LOOP;
    packet.payload[2] = 192U;
    packet.payload[3] = 127U;
    assert(!redbot_bench_read_wheel_targets(
        &packet, &left_rad_s, &right_rad_s, &control_mode
    ));
    packet.payload[2] = 160U;
    packet.payload[3] = 63U;
    packet.payload_length = 8U;
    assert(!redbot_bench_read_wheel_targets(
        &packet, &left_rad_s, &right_rad_s, &control_mode
    ));
    packet.payload_length = 9U;
    assert(!redbot_bench_read_wheel_targets(
        &packet, NULL, &right_rad_s, &control_mode
    ));
}

// Verifies: COM-001
static void test_bench_receiver_recovers_after_invalid_frames(void) {
    const redbot_packet_t command = {
        .message_type = REDBOT_BENCH_CMD_LEDS,
        .sequence = 7U,
        .payload_length = 4U,
        .payload = {255U, 0U, 127U, 64U},
    };
    uint8_t frame[REDBOT_PACKET_MAX_FRAME_SIZE];
    size_t frame_length = 0U;
    assert(redbot_packet_encode(&command, frame, sizeof(frame), &frame_length));

    redbot_bench_receiver_t receiver = {0};
    redbot_packet_t decoded = {0};
    for (size_t i = 0; i + 1U < frame_length; ++i) {
        assert(redbot_bench_receiver_feed(&receiver, frame[i], &decoded) ==
               REDBOT_BENCH_RX_INCOMPLETE);
    }
    assert(redbot_bench_receiver_feed(&receiver, 0U, &decoded) ==
           REDBOT_BENCH_RX_PACKET);
    uint8_t levels[4] = {0};
    assert(redbot_bench_read_leds(&decoded, levels));
    assert(memcmp(levels, command.payload, sizeof(levels)) == 0);

    frame[frame_length - 2U] ^= 1U;
    for (size_t i = 0; i + 1U < frame_length; ++i) {
        assert(redbot_bench_receiver_feed(&receiver, frame[i], &decoded) ==
               REDBOT_BENCH_RX_INCOMPLETE);
    }
    assert(redbot_bench_receiver_feed(&receiver, 0U, &decoded) ==
           REDBOT_BENCH_RX_INVALID);
    frame[frame_length - 2U] ^= 1U;

    for (size_t i = 0; i < REDBOT_PACKET_MAX_FRAME_SIZE; ++i) {
        assert(redbot_bench_receiver_feed(&receiver, 1U, &decoded) ==
               REDBOT_BENCH_RX_INCOMPLETE);
    }
    assert(redbot_bench_receiver_feed(&receiver, 0U, &decoded) ==
           REDBOT_BENCH_RX_INVALID);

    for (size_t i = 0; i + 1U < frame_length; ++i) {
        assert(redbot_bench_receiver_feed(&receiver, frame[i], &decoded) ==
               REDBOT_BENCH_RX_INCOMPLETE);
    }
    assert(redbot_bench_receiver_feed(&receiver, 0U, &decoded) ==
           REDBOT_BENCH_RX_PACKET);
    assert(redbot_bench_read_leds(&decoded, levels));
    assert(memcmp(levels, command.payload, sizeof(levels)) == 0);

    assert(redbot_bench_receiver_discard(&receiver));
    assert(redbot_bench_receiver_feed(&receiver, 0U, &decoded) ==
           REDBOT_BENCH_RX_INVALID);
    assert(!redbot_bench_receiver_discard(NULL));
}

// Verifies: COM-001
static void test_packet_protocol_rejects_invalid_frames(void) {
    redbot_packet_t packet = {
        .message_type = 0x01U,
        .sequence = 0x02U,
        .payload_length = 1U,
        .payload = {0xA5U},
    };
    uint8_t frame[REDBOT_PACKET_MAX_FRAME_SIZE];
    size_t frame_length = 0U;

    assert(!redbot_packet_encode(NULL, frame, sizeof(frame), &frame_length));
    assert(!redbot_packet_encode(&packet, NULL, sizeof(frame), &frame_length));
    assert(!redbot_packet_encode(&packet, frame, sizeof(frame), NULL));
    assert(!redbot_packet_encode(&packet, frame, 1U, &frame_length));

    packet.payload_length = REDBOT_PACKET_MAX_PAYLOAD_SIZE + 1U;
    assert(!redbot_packet_encode(&packet, frame, sizeof(frame), &frame_length));
    packet.payload_length = 1U;
    assert(redbot_packet_encode(&packet, frame, sizeof(frame), &frame_length));

    redbot_packet_t decoded = {
        .message_type = 0x7FU,
        .sequence = 0x7EU,
        .payload_length = 1U,
        .payload = {0x11U},
    };
    uint8_t corrupted[REDBOT_PACKET_MAX_FRAME_SIZE];
    memcpy(corrupted, frame, frame_length);
    corrupted[frame_length - 2U] ^= 0x01U;
    assert(!redbot_packet_decode(corrupted, frame_length, &decoded));
    assert(decoded.message_type == 0x7FU);
    assert(decoded.sequence == 0x7EU);
    assert(decoded.payload[0] == 0x11U);
    assert(!redbot_packet_decode(frame, frame_length - 1U, &decoded));
    assert(!redbot_packet_decode(NULL, frame_length, &decoded));
    assert(!redbot_packet_decode(frame, frame_length, NULL));
}

static void test_pid_response_and_output_limit(void) {
    redbot_pid_t pid;
    float output;

    assert(redbot_pid_init(&pid, 0.5f, 0.0f, 0.0f, -1.0f, 1.0f));
    assert(redbot_pid_step(&pid, 2.0f, 0.0f, 0.01f, &output));
    assert(output == 1.0f);

    assert(redbot_pid_init(&pid, 0.5f, 0.0f, 0.0f, -2.0f, 2.0f));
    assert(redbot_pid_step(&pid, 2.0f, 0.0f, 0.01f, &output));
    assert(output == 1.0f);
}

static void test_pid_anti_windup_and_invalid_input(void) {
    redbot_pid_t pid;
    float output = 0.0f;

    assert(redbot_pid_init(&pid, 0.5f, 1.0f, 0.0f, -1.0f, 1.0f));
    assert(redbot_pid_step(&pid, 10.0f, 0.0f, 1.0f, &output));
    assert(output == 1.0f);
    assert(pid.integral == 0.0f);

    assert(!redbot_pid_step(&pid, 1.0f, 0.0f, 0.0f, &output));
    assert(!redbot_pid_init(&pid, 1.0f, 0.0f, 0.0f, 1.0f, -1.0f));
}

static void test_pid_integral_accumulates(void) {
    redbot_pid_t pid;
    float output;

    assert(redbot_pid_init(&pid, 0.0f, 1.0f, 0.0f, -10.0f, 10.0f));
    assert(redbot_pid_step(&pid, 1.0f, 0.0f, 0.5f, &output));
    assert(output == 0.5f);
    assert(redbot_pid_step(&pid, 1.0f, 0.0f, 0.5f, &output));
    assert(output == 1.0f);
    assert(pid.integral == 1.0f);
}

static void test_pid_negative_saturation_holds_integral(void) {
    redbot_pid_t pid;
    float output;

    assert(redbot_pid_init(&pid, 0.5f, 1.0f, 0.0f, -1.0f, 1.0f));
    assert(redbot_pid_step(&pid, -10.0f, 0.0f, 1.0f, &output));
    assert(output == -1.0f);
    assert(pid.integral == 0.0f);
}

static void test_pid_rejects_negative_gains(void) {
    redbot_pid_t pid;

    assert(!redbot_pid_init(&pid, -0.1f, 0.0f, 0.0f, -1.0f, 1.0f));
    assert(!redbot_pid_init(&pid, 0.0f, -0.1f, 0.0f, -1.0f, 1.0f));
    assert(!redbot_pid_init(&pid, 0.0f, 0.0f, -0.1f, -1.0f, 1.0f));
    assert(redbot_pid_init(&pid, 0.0f, 0.0f, 0.0f, -1.0f, 1.0f));
}

int main(void) {
    test_hbridge_mapping();
    test_wheel_target_normalization();
    test_obstacle_guard_profile_and_hysteresis();
    test_obstacle_guard_rejects_invalid_input();
    test_drop_off_guard_blocks_forward_until_clear();
    test_drop_off_guard_latches_until_request_released();
    test_drop_off_guard_rejects_invalid_input();
    test_mcp23017_initialization_and_reads();
    test_drop_off_packet();
    test_hcsr04_pulse_conversion_and_range();
    test_mpu6050_initialization_and_samples();
    test_imu_packet();
    test_sht4x_samples_and_errors();
    test_environment_packet();
    test_ina260_initialization_and_samples();
    test_power_packet();
    test_odom_packet();
    test_watchdog_expiry_and_rollover();
    test_watchdog_configuration();
    test_packet_protocol_shared_vectors();
    test_packet_protocol_rejects_invalid_frames();
    test_bench_snapshot_packet();
    test_bench_info_and_health_packets();
    test_bench_protocol_rejects_invalid_input();
    test_bench_wheel_target_validation();
    test_bench_receiver_recovers_after_invalid_frames();
    test_pid_response_and_output_limit();
    test_pid_anti_windup_and_invalid_input();
    test_pid_integral_accumulates();
    test_pid_negative_saturation_holds_integral();
    test_pid_rejects_negative_gains();
    return 0;
}
