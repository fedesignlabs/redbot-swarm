#include "redbot/bench_protocol.h"
#include "redbot/hbridge.h"
#include "redbot/hcsr04.h"
#include "redbot/led_command_protocol.h"
#include "redbot/mpu6050.h"
#include "redbot/obstacle_guard.h"
#include "redbot/packet_protocol.h"
#include "redbot/pid.h"
#include "redbot/watchdog.h"
#include "redbot/wheel_target_protocol.h"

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

static void test_hcsr04_pulse_conversion_and_range(void) {
    uint32_t distance_mm = 999U;

    assert(redbot_hcsr04_pulse_to_distance_mm(1000U, &distance_mm));
    assert(distance_mm == 171U);
    assert(redbot_hcsr04_pulse_to_distance_mm(117U, &distance_mm));
    assert(distance_mm == 20U);
    assert(redbot_hcsr04_pulse_to_distance_mm(23300U, &distance_mm));
    assert(distance_mm == 3995U);

    distance_mm = 999U;
    assert(!redbot_hcsr04_pulse_to_distance_mm(0U, &distance_mm));
    assert(!redbot_hcsr04_pulse_to_distance_mm(100U, &distance_mm));
    assert(!redbot_hcsr04_pulse_to_distance_mm(30000U, &distance_mm));
    assert(!redbot_hcsr04_pulse_to_distance_mm(1000U, NULL));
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
    const redbot_mpu6050_bus_t bus = {fake_imu_read, fake_imu_write};
    memset(imu_registers, 0xff, sizeof(imu_registers));
    imu_registers[0x75] = 0x68;
    imu_operation = 0;
    imu_fail_operation = 0;
    assert(redbot_mpu6050_initialize(&bus));
    assert(imu_registers[0x6b] == 0x01);
    assert(imu_registers[0x1b] == 0x00);
    assert(imu_registers[0x1c] == 0x00);

    const uint8_t sample_bytes[] = {
        0x40, 0x00, 0x80, 0x00, 0xff, 0xff,
        0x12, 0x34,
        0x7f, 0xff, 0x00, 0x83, 0xff, 0x7d,
    };
    memcpy(&imu_registers[0x3b], sample_bytes, sizeof(sample_bytes));
    redbot_mpu6050_sample_t sample;
    assert(redbot_mpu6050_read(&bus, &sample));
    assert(sample.accel[0] == 16384);
    assert(sample.accel[1] == -32768);
    assert(sample.accel[2] == -1);
    assert(sample.gyro[0] == 32767);
    assert(sample.gyro[1] == 131);
    assert(sample.gyro[2] == -131);

    imu_registers[0x75] = 0x70;
    imu_operation = 0;
    assert(!redbot_mpu6050_initialize(&bus));
    assert(imu_operation == 1);
    imu_registers[0x75] = 0x68;
    for (int failure = 1; failure <= 4; ++failure) {
        imu_operation = 0;
        imu_fail_operation = failure;
        assert(!redbot_mpu6050_initialize(&bus));
    }
    imu_operation = 0;
    imu_fail_operation = 1;
    assert(!redbot_mpu6050_read(&bus, &sample));
    assert(sample.accel[0] == 16384);
}

static void test_imu_packet(void) {
    const redbot_mpu6050_sample_t sample = {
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

static void test_wheel_target_protocol(void) {
    float left_rad_s = 0.0f;
    float right_rad_s = 0.0f;

    assert(redbot_wheel_target_parse(
        "W,1.25,-0.75",
        &left_rad_s,
        &right_rad_s
    ));
    assert(left_rad_s == 1.25f);
    assert(right_rad_s == -0.75f);

    const char *invalid_frames[] = {
        "",
        "W",
        "W,",
        "W,1",
        "W,1,",
        "W,nan,0",
        "W,inf,0",
        "W,0,-inf",
        "W,1e1000,2",
        "W,1,2,3",
        "X,1,2",
        "W,1,2 trailing",
    };
    left_rad_s = 10.0f;
    right_rad_s = -10.0f;
    for (size_t index = 0;
         index < sizeof(invalid_frames) / sizeof(invalid_frames[0]);
         ++index) {
        assert(!redbot_wheel_target_parse(
            invalid_frames[index],
            &left_rad_s,
            &right_rad_s
        ));
        assert(left_rad_s == 10.0f);
        assert(right_rad_s == -10.0f);
    }

    assert(!redbot_wheel_target_parse(NULL, &left_rad_s, &right_rad_s));
    assert(!redbot_wheel_target_parse("W,1,2", NULL, &right_rad_s));
    assert(!redbot_wheel_target_parse("W,1,2", &left_rad_s, NULL));
}

static void test_led_command_protocol(void) {
    redbot_led_levels_t levels = {10, 20, 30, 40};

    assert(redbot_led_command_parse("L,0,1,255,42", &levels));
    assert(levels.left_a == 0);
    assert(levels.left_b == 1);
    assert(levels.right_a == 255);
    assert(levels.right_b == 42);

    const char *invalid_frames[] = {
        "",
        "L",
        "L,",
        "L,1,2,3",
        "L,1,2,3,4,5",
        "L,-1,2,3,4",
        "L,256,2,3,4",
        "L,1,2,3,4 trailing",
        "L,1,,3,4",
        "X,1,2,3,4",
    };
    levels.left_a = 10;
    levels.left_b = 20;
    levels.right_a = 30;
    levels.right_b = 40;
    for (size_t index = 0;
         index < sizeof(invalid_frames) / sizeof(invalid_frames[0]);
         ++index) {
        assert(!redbot_led_command_parse(invalid_frames[index], &levels));
        assert(levels.left_a == 10);
        assert(levels.left_b == 20);
        assert(levels.right_a == 30);
        assert(levels.right_b == 40);
    }

    assert(!redbot_led_command_parse(NULL, &levels));
    assert(!redbot_led_command_parse("L,0,0,0,0", NULL));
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
    assert(vector_count == 11U);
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
    test_hcsr04_pulse_conversion_and_range();
    test_mpu6050_initialization_and_samples();
    test_imu_packet();
    test_watchdog_expiry_and_rollover();
    test_watchdog_configuration();
    test_wheel_target_protocol();
    test_led_command_protocol();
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
