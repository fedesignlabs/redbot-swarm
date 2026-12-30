#ifndef REDBOT_BENCH_PROTOCOL_H
#define REDBOT_BENCH_PROTOCOL_H

#include "ina260.h"
#include "mpu6050.h"
#include "redbot/packet_protocol.h"
#include "sht4x.h"

#define REDBOT_BENCH_PROTOCOL_VERSION 1U
#define REDBOT_BENCH_FIRMWARE_VERSION_MAX_LENGTH 48U
#define REDBOT_BENCH_HEALTH_PAYLOAD_SIZE 40U

enum {
    REDBOT_BENCH_CMD_WHEEL_VEL = 0x02,
    REDBOT_BENCH_CMD_LEDS = 0x03,
    REDBOT_BENCH_DRIVE_DISABLED = 0,
    REDBOT_BENCH_DRIVE_OPEN_LOOP = 1,
    REDBOT_BENCH_DRIVE_CLOSED_LOOP = 2,
    REDBOT_BENCH_TEL_INFO_ACK = 0x81,
    REDBOT_BENCH_TEL_ODOM_RAW = 0x82,
    REDBOT_BENCH_TEL_IMU = 0x83,
    REDBOT_BENCH_TEL_SAFETY_IO = 0x84,
    REDBOT_BENCH_TEL_RANGE = 0x85,
    REDBOT_BENCH_TEL_POWER = 0x86,
    REDBOT_BENCH_TEL_SNAPSHOT = 0x87,
    REDBOT_BENCH_TEL_HEALTH = 0x88,
    REDBOT_BENCH_TEL_ENVIRONMENT = 0x89,
    REDBOT_BENCH_TEL_DROP_OFF = 0x8a,
    REDBOT_BENCH_RANGE_OK = 0,
    REDBOT_BENCH_RANGE_TIMEOUT = 1,
    REDBOT_BENCH_RANGE_OUT_OF_RANGE = 2,
    REDBOT_BENCH_DROP_OFF_OK = 0,
    REDBOT_BENCH_DROP_OFF_ERROR = 1,
    REDBOT_BENCH_DROP_OFF_MASK_MAX = 0x07,
    REDBOT_BENCH_BOARD_UNKNOWN = 0,
    REDBOT_BENCH_BOARD_PICO2 = 1,
    REDBOT_BENCH_BOARD_PICO2_W = 2,
};

enum {
    REDBOT_BENCH_TASK_UART,
    REDBOT_BENCH_TASK_INPUTS,
    REDBOT_BENCH_TASK_RANGE,
    REDBOT_BENCH_TASK_IMU,
    REDBOT_BENCH_TASK_COUNT,
};

typedef struct {
    bool button;
    bool front;
    bool rear;
    bool motor_paused;
    uint16_t button_count;
    uint8_t range_status;
    uint16_t range_mm;
    uint8_t drop_off_status;
    uint8_t drop_off_mask;
} redbot_bench_sensors_t;

typedef struct {
    uint32_t uptime_ms;
    uint32_t free_heap_bytes;
    uint32_t min_free_heap_bytes;
    uint32_t rx_invalid_frames;
    uint32_t rx_overflows;
    uint32_t rx_unsupported;
    uint16_t stack_free_words[REDBOT_BENCH_TASK_COUNT];
    uint16_t task_age_ms[REDBOT_BENCH_TASK_COUNT];
} redbot_bench_health_t;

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
bool redbot_bench_read_wheel_targets(
    const redbot_packet_t *packet,
    float *left_rad_s,
    float *right_rad_s,
    uint8_t *control_mode
);
bool redbot_bench_imu_packet(
    const mpu6050_sample_t *sample,
    uint8_t sequence,
    redbot_packet_t *packet
);
bool redbot_bench_environment_packet(
    const sht4x_sample_t *sample,
    uint8_t sequence,
    redbot_packet_t *packet
);
bool redbot_bench_power_packet(
    const ina260_sample_t *sample,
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
bool redbot_bench_drop_off_packet(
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
bool redbot_bench_info_packet(
    uint8_t board,
    const char *firmware_version,
    uint8_t sequence,
    redbot_packet_t *packet
);
bool redbot_bench_health_packet(
    const redbot_bench_health_t *health,
    uint8_t sequence,
    redbot_packet_t *packet
);

typedef struct {
    uint32_t sampled_at_us;
    int32_t left_count;
    int32_t right_count;
} redbot_bench_odometry_t;

bool redbot_bench_odom_packet(
    const redbot_bench_odometry_t *sample,
    uint8_t sequence,
    redbot_packet_t *packet
);

#endif
