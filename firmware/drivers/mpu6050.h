#ifndef MPU6050_H
#define MPU6050_H

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

typedef struct {
    bool (*read)(uint8_t reg, uint8_t *data, size_t length);
    bool (*write)(uint8_t reg, uint8_t value);
} mpu6050_bus_t;

typedef struct {
    int16_t accel[3];
    int16_t gyro[3];
} mpu6050_sample_t;

bool mpu6050_initialize(const mpu6050_bus_t *bus);
bool mpu6050_read(const mpu6050_bus_t *bus, mpu6050_sample_t *sample);

#endif
