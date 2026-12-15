#ifndef REDBOT_BENCH_PROTOCOL_H
#define REDBOT_BENCH_PROTOCOL_H

#include "redbot/packet_protocol.h"
#include "redbot/mpu6050.h"

enum {
    REDBOT_BENCH_CMD_LEDS = 0x03,
    REDBOT_BENCH_TEL_IMU = 0x83,
    REDBOT_BENCH_TEL_SAFETY_IO = 0x84,
    REDBOT_BENCH_TEL_RANGE = 0x85,
    REDBOT_BENCH_TEL_SNAPSHOT = 0x87,
    REDBOT_BENCH_RANGE_OK = 0,
    REDBOT_BENCH_RANGE_TIMEOUT = 1,
    REDBOT_BENCH_RANGE_OUT_OF_RANGE = 2,
};

typedef struct {
    bool button;
    bool front;
    bool rear;
    uint16_t button_count;
    uint8_t range_status;
    uint16_t range_mm;
} redbot_bench_sensors_t;

typedef struct {
    uint8_t frame[REDBOT_PACKET_MAX_FRAME_SIZE];
    size_t length;
    bool discarding;
} redbot_bench_receiver_t;

typedef enum {
    REDBOT_BENCH_RX_INCOMPLETE,
    REDBOT_BENCH_RX_PACKET,
    REDBOT_BENCH_RX_INVALID,
} redbot_bench_rx_result_t;

bool redbot_bench_receiver_discard(redbot_bench_receiver_t *receiver);
redbot_bench_rx_result_t redbot_bench_receiver_feed(
    redbot_bench_receiver_t *receiver,
    uint8_t byte,
    redbot_packet_t *packet
);
bool redbot_bench_read_leds(const redbot_packet_t *packet, uint8_t levels[4]);
bool redbot_bench_imu_packet(
    const redbot_mpu6050_sample_t *sample,
    uint8_t sequence,
    redbot_packet_t *packet
);
bool redbot_bench_safety_packet(
    const redbot_bench_sensors_t *sensors,
    uint8_t sequence,
    redbot_packet_t *packet
);
bool redbot_bench_range_packet(
    const redbot_bench_sensors_t *sensors,
    uint8_t sequence,
    redbot_packet_t *packet
);
bool redbot_bench_snapshot_packet(
    const redbot_bench_sensors_t *sensors,
    uint32_t timestamp_ms,
    uint32_t range_age_ms,
    uint64_t boot_id,
    uint32_t snapshot_index,
    redbot_packet_t *packet
);

#endif
