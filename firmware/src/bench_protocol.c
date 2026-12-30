#include "redbot/bench_protocol.h"

#include <math.h>
#include <string.h>

_Static_assert(sizeof(float) == sizeof(uint32_t), "UART wheel targets require f32");

static uint32_t read_u32_le(const uint8_t *source) {
    return (uint32_t)source[0] |
        ((uint32_t)source[1] << 8) |
        ((uint32_t)source[2] << 16) |
        ((uint32_t)source[3] << 24);
}

bool redbot_bench_receiver_discard(redbot_bench_receiver_t *receiver) {
    if (receiver == NULL) {
        return false;
    }
    receiver->length = 0U;
    receiver->discarding = true;
    return true;
}

redbot_bench_rx_result_t redbot_bench_receiver_feed(
    redbot_bench_receiver_t *receiver,
    uint8_t byte,
    redbot_packet_t *packet
) {
    if (receiver == NULL || packet == NULL) {
        return REDBOT_BENCH_RX_INVALID;
    }
    if (receiver->length >= sizeof(receiver->frame)) {
        (void)redbot_bench_receiver_discard(receiver);
    }
    if (byte == 0U) {
        if (receiver->discarding) {
            receiver->discarding = false;
            receiver->length = 0U;
            return REDBOT_BENCH_RX_INVALID;
        }
        if (receiver->length == 0U) {
            return REDBOT_BENCH_RX_INCOMPLETE;
        }
        receiver->frame[receiver->length++] = 0U;
        const bool valid = redbot_packet_decode(
            receiver->frame, receiver->length, packet
        );
        receiver->length = 0U;
        return valid ? REDBOT_BENCH_RX_PACKET : REDBOT_BENCH_RX_INVALID;
    }
    if (!receiver->discarding) {
        if (receiver->length >= sizeof(receiver->frame) - 1U) {
            (void)redbot_bench_receiver_discard(receiver);
        } else {
            receiver->frame[receiver->length++] = byte;
        }
    }
    return REDBOT_BENCH_RX_INCOMPLETE;
}

bool redbot_bench_read_leds(const redbot_packet_t *packet, uint8_t levels[4]) {
    if (packet == NULL || levels == NULL ||
        packet->message_type != REDBOT_BENCH_CMD_LEDS ||
        packet->payload_length != 4U) {
        return false;
    }
    memcpy(levels, packet->payload, 4U);
    return true;
}

bool redbot_bench_read_wheel_targets(
    const redbot_packet_t *packet,
    float *left_rad_s,
    float *right_rad_s,
    uint8_t *control_mode
) {
    if (packet == NULL || left_rad_s == NULL || right_rad_s == NULL ||
        control_mode == NULL ||
        packet->message_type != REDBOT_BENCH_CMD_WHEEL_VEL ||
        packet->payload_length != 9U ||
        packet->payload[8] > REDBOT_BENCH_DRIVE_CLOSED_LOOP) {
        return false;
    }

    const uint32_t left_bits = read_u32_le(&packet->payload[0]);
    const uint32_t right_bits = read_u32_le(&packet->payload[4]);
    float left;
    float right;
    memcpy(&left, &left_bits, sizeof(left));
    memcpy(&right, &right_bits, sizeof(right));
    if (!isfinite(left) || !isfinite(right)) {
        return false;
    }

    *left_rad_s = left;
    *right_rad_s = right;
    *control_mode = packet->payload[8];
    return true;
}

bool redbot_bench_imu_packet(
    const mpu6050_sample_t *sample,
    uint8_t sequence,
    redbot_packet_t *packet
) {
    if (packet == NULL) {
        return false;
    }
    redbot_packet_t result = {
        .message_type = REDBOT_BENCH_TEL_IMU,
        .sequence = sequence,
        .payload_length = 13U,
    };
    result.payload[0] = sample == NULL ? 1U : 0U;
    if (sample != NULL) {
        for (size_t i = 0; i < 6U; ++i) {
            const uint16_t value = (uint16_t)(
                i < 3U ? sample->accel[i] : sample->gyro[i - 3U]
            );
            result.payload[1U + i * 2U] = (uint8_t)value;
            result.payload[2U + i * 2U] = (uint8_t)(value >> 8);
        }
    }
    *packet = result;
    return true;
}

bool redbot_bench_environment_packet(
    const sht4x_sample_t *sample,
    uint8_t sequence,
    redbot_packet_t *packet
) {
    if (packet == NULL) {
        return false;
    }
    redbot_packet_t result = {
        .message_type = REDBOT_BENCH_TEL_ENVIRONMENT,
        .sequence = sequence,
        .payload_length = 5U,
    };
    result.payload[0] = sample == NULL ? 1U : 0U;
    if (sample != NULL) {
        result.payload[1] = (uint8_t)sample->temperature_raw;
        result.payload[2] = (uint8_t)(sample->temperature_raw >> 8);
        result.payload[3] = (uint8_t)sample->humidity_raw;
        result.payload[4] = (uint8_t)(sample->humidity_raw >> 8);
    }
    *packet = result;
    return true;
}

bool redbot_bench_power_packet(
    const ina260_sample_t *sample,
    uint8_t sequence,
    redbot_packet_t *packet
) {
    if (packet == NULL) {
        return false;
    }
    redbot_packet_t result = {
        .message_type = REDBOT_BENCH_TEL_POWER,
        .sequence = sequence,
        .payload_length = 5U,
    };
    result.payload[0] = sample == NULL ? 1U : 0U;
    if (sample != NULL) {
        const uint16_t current = (uint16_t)sample->current_raw;
        result.payload[1] = (uint8_t)sample->voltage_raw;
        result.payload[2] = (uint8_t)(sample->voltage_raw >> 8);
        result.payload[3] = (uint8_t)current;
        result.payload[4] = (uint8_t)(current >> 8);
    }
    *packet = result;
    return true;
}

bool redbot_bench_safety_packet(
    const redbot_bench_sensors_t *sensors,
    uint8_t sequence,
    redbot_packet_t *packet
) {
    if (sensors == NULL || packet == NULL) {
        return false;
    }
    const redbot_packet_t result = {
        .message_type = REDBOT_BENCH_TEL_SAFETY_IO,
        .sequence = sequence,
        .payload_length = 7U,
        .payload = {
            (uint8_t)((sensors->front ? 1U : 0U) |
                      (sensors->rear ? 2U : 0U)),
            sensors->button ? 1U : 0U,
            (uint8_t)sensors->button_count,
            (uint8_t)(sensors->button_count >> 8),
            sensors->motor_paused ? 1U : 0U, 0U, 0U,
        },
    };
    *packet = result;
    return true;
}

bool redbot_bench_range_packet(
    const redbot_bench_sensors_t *sensors,
    uint8_t sequence,
    redbot_packet_t *packet
) {
    if (sensors == NULL || packet == NULL ||
        sensors->range_status > REDBOT_BENCH_RANGE_OUT_OF_RANGE ||
        (sensors->range_status == REDBOT_BENCH_RANGE_OK &&
         (sensors->range_mm < 20U || sensors->range_mm > 4000U))) {
        return false;
    }
    const redbot_packet_t result = {
        .message_type = REDBOT_BENCH_TEL_RANGE,
        .sequence = sequence,
        .payload_length = 5U,
        .payload = {
            sensors->range_status,
            (uint8_t)sensors->range_mm,
            (uint8_t)(sensors->range_mm >> 8),
            0xFFU, 0xFFU,
        },
    };
    *packet = result;
    return true;
}

bool redbot_bench_drop_off_packet(
    const redbot_bench_sensors_t *sensors,
    uint8_t sequence,
    redbot_packet_t *packet
) {
    if (sensors == NULL || packet == NULL ||
        sensors->drop_off_status > REDBOT_BENCH_DROP_OFF_ERROR ||
        sensors->drop_off_mask > REDBOT_BENCH_DROP_OFF_MASK_MAX ||
        (sensors->drop_off_status == REDBOT_BENCH_DROP_OFF_ERROR &&
         sensors->drop_off_mask != 0U)) {
        return false;
    }
    const redbot_packet_t result = {
        .message_type = REDBOT_BENCH_TEL_DROP_OFF,
        .sequence = sequence,
        .payload_length = 2U,
        .payload = {sensors->drop_off_status, sensors->drop_off_mask},
    };
    *packet = result;
    return true;
}

bool redbot_bench_snapshot_packet(
    const redbot_bench_sensors_t *sensors,
    uint32_t timestamp_ms,
    uint32_t range_age_ms,
    uint64_t boot_id,
    uint32_t snapshot_index,
    redbot_packet_t *packet
) {
    redbot_packet_t range;
    if (packet == NULL ||
        !redbot_bench_range_packet(sensors, (uint8_t)snapshot_index, &range)) {
        return false;
    }
    const redbot_packet_t result = {
        .message_type = REDBOT_BENCH_TEL_SNAPSHOT,
        .sequence = (uint8_t)snapshot_index,
        .payload_length = 26U,
        .payload = {
            (uint8_t)timestamp_ms, (uint8_t)(timestamp_ms >> 8),
            (uint8_t)(timestamp_ms >> 16), (uint8_t)(timestamp_ms >> 24),
            (uint8_t)((sensors->front ? 1U : 0U) |
                      (sensors->rear ? 2U : 0U) |
                      (sensors->button ? 4U : 0U)),
            range.payload[0], range.payload[1], range.payload[2],
            (uint8_t)range_age_ms, (uint8_t)(range_age_ms >> 8),
            (uint8_t)(range_age_ms >> 16), (uint8_t)(range_age_ms >> 24),
            (uint8_t)boot_id, (uint8_t)(boot_id >> 8),
            (uint8_t)(boot_id >> 16), (uint8_t)(boot_id >> 24),
            (uint8_t)(boot_id >> 32), (uint8_t)(boot_id >> 40),
            (uint8_t)(boot_id >> 48), (uint8_t)(boot_id >> 56),
            (uint8_t)snapshot_index, (uint8_t)(snapshot_index >> 8),
            (uint8_t)(snapshot_index >> 16), (uint8_t)(snapshot_index >> 24),
            (uint8_t)sensors->button_count, (uint8_t)(sensors->button_count >> 8),
        },
    };
    *packet = result;
    return true;
}

bool redbot_bench_info_packet(
    uint8_t board,
    const char *firmware_version,
    uint8_t sequence,
    redbot_packet_t *packet
) {
    if (firmware_version == NULL || packet == NULL ||
        board > REDBOT_BENCH_BOARD_PICO2_W) {
        return false;
    }
    size_t length = 0U;
    while (firmware_version[length] != '\0') {
        const unsigned char value = (unsigned char)firmware_version[length];
        if (length >= REDBOT_BENCH_FIRMWARE_VERSION_MAX_LENGTH ||
            value < 0x21U || value > 0x7EU) {
            return false;
        }
        ++length;
    }
    if (length == 0U) {
        return false;
    }
    redbot_packet_t result = {
        .message_type = REDBOT_BENCH_TEL_INFO_ACK,
        .sequence = sequence,
        .payload_length = (uint8_t)(2U + length),
        .payload = {REDBOT_BENCH_PROTOCOL_VERSION, board},
    };
    memcpy(&result.payload[2], firmware_version, length);
    *packet = result;
    return true;
}

static void put_u16(uint8_t *destination, uint16_t value) {
    destination[0] = (uint8_t)value;
    destination[1] = (uint8_t)(value >> 8);
}

static void put_u32(uint8_t *destination, uint32_t value) {
    put_u16(destination, (uint16_t)value);
    put_u16(&destination[2], (uint16_t)(value >> 16));
}

bool redbot_bench_health_packet(
    const redbot_bench_health_t *health,
    uint8_t sequence,
    redbot_packet_t *packet
) {
    if (health == NULL || packet == NULL) {
        return false;
    }
    redbot_packet_t result = {
        .message_type = REDBOT_BENCH_TEL_HEALTH,
        .sequence = sequence,
        .payload_length = REDBOT_BENCH_HEALTH_PAYLOAD_SIZE,
    };
    const uint32_t counters[] = {
        health->uptime_ms,
        health->free_heap_bytes,
        health->min_free_heap_bytes,
        health->rx_invalid_frames,
        health->rx_overflows,
        health->rx_unsupported,
    };
    for (size_t i = 0; i < sizeof(counters) / sizeof(counters[0]); ++i) {
        put_u32(&result.payload[i * 4U], counters[i]);
    }
    for (size_t i = 0; i < REDBOT_BENCH_TASK_COUNT; ++i) {
        put_u16(&result.payload[24U + i * 2U], health->stack_free_words[i]);
        put_u16(&result.payload[32U + i * 2U], health->task_age_ms[i]);
    }
    *packet = result;
    return true;
}

bool redbot_bench_odom_packet(
    const redbot_bench_odometry_t *sample,
    uint8_t sequence,
    redbot_packet_t *packet
) {
    if (sample == NULL || packet == NULL) {
        return false;
    }
    redbot_packet_t result = {
        .message_type = REDBOT_BENCH_TEL_ODOM_RAW,
        .sequence = sequence,
        .payload_length = 12U,
    };
    put_u32(&result.payload[0], sample->sampled_at_us);
    put_u32(&result.payload[4], (uint32_t)sample->left_count);
    put_u32(&result.payload[8], (uint32_t)sample->right_count);
    *packet = result;
    return true;
}
