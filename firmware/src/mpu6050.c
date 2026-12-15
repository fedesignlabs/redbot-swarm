#include "redbot/mpu6050.h"

static int16_t read_signed_be(const uint8_t *bytes) {
    const int32_t value = ((int32_t)bytes[0] << 8) | bytes[1];
    return (int16_t)(value >= 32768 ? value - 65536 : value);
}

bool redbot_mpu6050_initialize(const redbot_mpu6050_bus_t *bus) {
    uint8_t identity;
    if (bus == NULL || bus->read == NULL || bus->write == NULL ||
        !bus->read(0x75, &identity, 1) || (identity & 0x7eU) != 0x68U) {
        return false;
    }

    return bus->write(0x6b, 0x01) &&
           bus->write(0x1b, 0x00) &&
           bus->write(0x1c, 0x00);
}

bool redbot_mpu6050_read(
    const redbot_mpu6050_bus_t *bus, redbot_mpu6050_sample_t *sample
) {
    uint8_t data[14];
    if (bus == NULL || bus->read == NULL || sample == NULL ||
        !bus->read(0x3b, data, sizeof(data))) {
        return false;
    }
    for (size_t i = 0; i < 3; ++i) {
        sample->accel[i] = read_signed_be(&data[i * 2]);
        sample->gyro[i] = read_signed_be(&data[8 + i * 2]);
    }
    return true;
}
