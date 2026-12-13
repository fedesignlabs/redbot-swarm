#include "redbot/bench_protocol.h"

#include <string.h>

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
            1U, 0U, 0U,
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
