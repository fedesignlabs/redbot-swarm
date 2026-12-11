#ifndef REDBOT_HCSR04_H
#define REDBOT_HCSR04_H

#include <stdbool.h>
#include <stdint.h>

bool redbot_hcsr04_pulse_to_distance_mm(
    uint32_t echo_pulse_us,
    uint32_t *distance_mm
);

#endif
