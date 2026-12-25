#ifndef SHT4X_H
#define SHT4X_H

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

typedef struct {
    bool (*write)(uint8_t command);
    bool (*read)(uint8_t *data, size_t length);
    void (*delay_ms)(uint32_t duration_ms);
} sht4x_bus_t;

typedef struct {
    uint16_t temperature_raw;
    uint16_t humidity_raw;
} sht4x_sample_t;

bool sht4x_read(const sht4x_bus_t *bus, sht4x_sample_t *sample);

#endif
