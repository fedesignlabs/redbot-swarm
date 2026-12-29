#ifndef INA260_H
#define INA260_H

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

typedef struct {
    bool (*read)(uint8_t reg, uint8_t *data, size_t length);
    bool (*write)(uint8_t reg, uint16_t value);
} ina260_bus_t;

// Both values are in units of 1.25 mV or 1.25 mA.
typedef struct {
    uint16_t voltage_raw;
    int16_t current_raw;
} ina260_sample_t;

// The first averaged sample is ready about 160 ms after initialization.
bool ina260_initialize(const ina260_bus_t *bus);
bool ina260_read(const ina260_bus_t *bus, ina260_sample_t *sample);

#endif
