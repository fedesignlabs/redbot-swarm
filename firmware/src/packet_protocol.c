#include "redbot/packet_protocol.h"

#include <string.h>

#define PACKET_HEADER_SIZE 3U
#define PACKET_CRC_SIZE 2U
#define PACKET_MAX_DECODED_SIZE \
    (PACKET_HEADER_SIZE + REDBOT_PACKET_MAX_PAYLOAD_SIZE + PACKET_CRC_SIZE)

static uint16_t packet_crc16(const uint8_t *data, size_t length) {
    uint16_t crc = 0xFFFFU;

    for (size_t index = 0; index < length; ++index) {
        crc ^= (uint16_t)data[index] << 8;
        for (size_t bit = 0; bit < 8U; ++bit) {
            if ((crc & 0x8000U) != 0U) {
                crc = (uint16_t)((crc << 1) ^ 0x1021U);
            } else {
                crc = (uint16_t)(crc << 1);
            }
        }
    }

    return crc;
}

static bool cobs_encode(
    const uint8_t *input,
    size_t input_length,
    uint8_t *output,
    size_t output_capacity,
    size_t *output_length
) {
    if (input == NULL || output == NULL || output_length == NULL ||
        output_capacity == 0U) {
        return false;
    }

    size_t code_index = 0U;
    size_t write_index = 1U;
    uint8_t code = 1U;

    for (size_t read_index = 0U; read_index < input_length; ++read_index) {
        if (input[read_index] == 0U) {
            if (code_index >= output_capacity || write_index >= output_capacity) {
                return false;
            }
            output[code_index] = code;
            code_index = write_index++;
            code = 1U;
        } else {
            if (write_index >= output_capacity) {
                return false;
            }
            output[write_index++] = input[read_index];
            ++code;
            if (code == 0xFFU) {
                output[code_index] = code;
                code_index = write_index++;
                code = 1U;
            }
        }
    }

    if (code_index >= output_capacity) {
        return false;
    }
    output[code_index] = code;
    *output_length = write_index;
    return true;
}

static bool cobs_decode(
    const uint8_t *input,
    size_t input_length,
    uint8_t *output,
    size_t output_capacity,
    size_t *output_length
) {
    if (input == NULL || output == NULL || output_length == NULL) {
        return false;
    }

    size_t read_index = 0U;
    size_t write_index = 0U;

    while (read_index < input_length) {
        const uint8_t code = input[read_index++];
        if (code == 0U) {
            return false;
        }

        const size_t copy_length = (size_t)code - 1U;
        if (copy_length > input_length - read_index ||
            write_index > output_capacity ||
            copy_length > output_capacity - write_index) {
            return false;
        }

        for (size_t offset = 0U; offset < copy_length; ++offset) {
            const uint8_t value = input[read_index++];
            if (value == 0U) {
                return false;
            }
            output[write_index++] = value;
        }

        if (code != 0xFFU && read_index < input_length) {
            if (write_index >= output_capacity) {
                return false;
            }
            output[write_index++] = 0U;
        }
    }

    *output_length = write_index;
    return true;
}

bool redbot_packet_encode(
    const redbot_packet_t *packet,
    uint8_t *frame,
    size_t frame_capacity,
    size_t *frame_length
) {
    if (packet == NULL || frame == NULL || frame_length == NULL ||
        packet->payload_length > REDBOT_PACKET_MAX_PAYLOAD_SIZE) {
        return false;
    }

    uint8_t decoded[PACKET_MAX_DECODED_SIZE];
    decoded[0] = packet->message_type;
    decoded[1] = packet->sequence;
    decoded[2] = packet->payload_length;
    memcpy(decoded + PACKET_HEADER_SIZE, packet->payload, packet->payload_length);

    const size_t body_length = PACKET_HEADER_SIZE + packet->payload_length;
    const uint16_t crc = packet_crc16(decoded, body_length);
    decoded[body_length] = (uint8_t)(crc & 0xFFU);
    decoded[body_length + 1U] = (uint8_t)(crc >> 8);

    uint8_t encoded[REDBOT_PACKET_MAX_FRAME_SIZE];
    size_t encoded_length = 0U;
    if (!cobs_encode(
            decoded,
            body_length + PACKET_CRC_SIZE,
            encoded,
            sizeof(encoded) - 1U,
            &encoded_length
        ) ||
        encoded_length + 1U > frame_capacity ||
        encoded_length + 1U > REDBOT_PACKET_MAX_FRAME_SIZE) {
        return false;
    }

    encoded[encoded_length] = 0U;
    memcpy(frame, encoded, encoded_length + 1U);
    *frame_length = encoded_length + 1U;
    return true;
}

bool redbot_packet_decode(
    const uint8_t *frame,
    size_t frame_length,
    redbot_packet_t *packet
) {
    if (frame == NULL || packet == NULL || frame_length < 2U ||
        frame_length > REDBOT_PACKET_MAX_FRAME_SIZE ||
        frame[frame_length - 1U] != 0U) {
        return false;
    }

    uint8_t decoded[PACKET_MAX_DECODED_SIZE];
    size_t decoded_length = 0U;
    if (!cobs_decode(
            frame,
            frame_length - 1U,
            decoded,
            sizeof(decoded),
            &decoded_length
        ) ||
        decoded_length < PACKET_HEADER_SIZE + PACKET_CRC_SIZE) {
        return false;
    }

    const uint8_t payload_length = decoded[2];
    const size_t body_length = PACKET_HEADER_SIZE + payload_length;
    if (payload_length > REDBOT_PACKET_MAX_PAYLOAD_SIZE ||
        decoded_length != body_length + PACKET_CRC_SIZE) {
        return false;
    }

    const uint16_t expected_crc = packet_crc16(decoded, body_length);
    const uint16_t received_crc = (uint16_t)decoded[body_length] |
        ((uint16_t)decoded[body_length + 1U] << 8);
    if (received_crc != expected_crc) {
        return false;
    }

    redbot_packet_t decoded_packet = {
        .message_type = decoded[0],
        .sequence = decoded[1],
        .payload_length = payload_length,
    };
    memcpy(
        decoded_packet.payload,
        decoded + PACKET_HEADER_SIZE,
        payload_length
    );
    *packet = decoded_packet;
    return true;
}
