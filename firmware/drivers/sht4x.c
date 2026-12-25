#include "sht4x.h"

enum {
    MEASURE_HIGH_PRECISION = 0xfd,
    MEASURE_DELAY_MS = 10,
};

static uint8_t crc8(const uint8_t *data, size_t length) {
    uint8_t crc = 0xffU;
    for (size_t i = 0; i < length; ++i) {
        crc ^= data[i];
        for (int bit = 0; bit < 8; ++bit) {
            const uint8_t polynomial = (crc & 0x80U) != 0U ? 0x31U : 0U;
            crc = (uint8_t)((crc << 1) ^ polynomial);
        }
    }
    return crc;
}

bool sht4x_read(const sht4x_bus_t *bus, sht4x_sample_t *sample) {
    uint8_t data[6];
    if (bus == NULL || bus->write == NULL || bus->read == NULL ||
        bus->delay_ms == NULL || sample == NULL ||
        !bus->write(MEASURE_HIGH_PRECISION)) {
        return false;
    }
    bus->delay_ms(MEASURE_DELAY_MS);
    if (!bus->read(data, sizeof(data)) ||
        crc8(&data[0], 2) != data[2] || crc8(&data[3], 2) != data[5]) {
        return false;
    }
    sample->temperature_raw = (uint16_t)((data[0] << 8) | data[1]);
    sample->humidity_raw = (uint16_t)((data[3] << 8) | data[4]);
    return true;
}
