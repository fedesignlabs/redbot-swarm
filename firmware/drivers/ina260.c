#include "ina260.h"

enum {
    REG_CONFIG = 0x00,
    REG_CURRENT = 0x01,
    REG_BUS_VOLTAGE = 0x02,
    REG_MANUFACTURER_ID = 0xfe,
    REG_DIE_ID = 0xff,
    // Continuous voltage and current, 1.1 ms conversions, 64-sample average.
    CONFIG_VALUE = 0x6727,
    MANUFACTURER_ID = 0x5449,
    DIE_ID = 0x2270,
    DIE_ID_MASK = 0xfff0,
};

static bool read_register(const ina260_bus_t *bus, uint8_t reg, uint16_t *value) {
    uint8_t data[2];
    if (!bus->read(reg, data, sizeof(data))) {
        return false;
    }
    *value = (uint16_t)((data[0] << 8) | data[1]);
    return true;
}

bool ina260_initialize(const ina260_bus_t *bus) {
    uint16_t manufacturer;
    uint16_t die;
    return bus != NULL && bus->read != NULL && bus->write != NULL &&
           read_register(bus, REG_MANUFACTURER_ID, &manufacturer) &&
           manufacturer == MANUFACTURER_ID &&
           read_register(bus, REG_DIE_ID, &die) &&
           (die & DIE_ID_MASK) == DIE_ID &&
           bus->write(REG_CONFIG, CONFIG_VALUE);
}

bool ina260_read(const ina260_bus_t *bus, ina260_sample_t *sample) {
    uint16_t config;
    uint16_t current;
    uint16_t voltage;
    // A changed configuration means the sensor lost power and was reset.
    if (bus == NULL || bus->read == NULL || sample == NULL ||
        !read_register(bus, REG_CONFIG, &config) || config != CONFIG_VALUE ||
        !read_register(bus, REG_CURRENT, &current) ||
        !read_register(bus, REG_BUS_VOLTAGE, &voltage)) {
        return false;
    }
    sample->voltage_raw = voltage;
    sample->current_raw = (int16_t)current;
    return true;
}
