#ifndef REDBOT_MPU6050_H
#define REDBOT_MPU6050_H

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

typedef struct {
    bool (*read)(uint8_t reg, uint8_t *data, size_t length);
    bool (*write)(uint8_t reg, uint8_t value);
} redbot_mpu6050_bus_t;

typedef struct {
    int16_t accel[3];
    int16_t gyro[3];
} redbot_mpu6050_sample_t;

bool redbot_mpu6050_initialize(const redbot_mpu6050_bus_t *bus);
bool redbot_mpu6050_read(
    const redbot_mpu6050_bus_t *bus, redbot_mpu6050_sample_t *sample
);

#endif
