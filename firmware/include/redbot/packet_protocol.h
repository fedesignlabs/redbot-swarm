#ifndef REDBOT_PACKET_PROTOCOL_H
#define REDBOT_PACKET_PROTOCOL_H

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

#define REDBOT_PACKET_MAX_PAYLOAD_SIZE 56U
#define REDBOT_PACKET_MAX_FRAME_SIZE 64U

typedef struct {
    uint8_t message_type;
    uint8_t sequence;
    uint8_t payload_length;
    uint8_t payload[REDBOT_PACKET_MAX_PAYLOAD_SIZE];
} redbot_packet_t;

bool redbot_packet_encode(
    const redbot_packet_t *packet,
    uint8_t *frame,
    size_t frame_capacity,
    size_t *frame_length
);

bool redbot_packet_decode(
    const uint8_t *frame,
    size_t frame_length,
    redbot_packet_t *packet
);

#endif
