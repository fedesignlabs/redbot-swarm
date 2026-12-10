#include "redbot/hcsr04.h"

#include <stddef.h>

bool redbot_hcsr04_pulse_to_distance_mm(
    uint32_t echo_pulse_us,
    uint32_t *distance_mm
) {
    if (echo_pulse_us == 0U || distance_mm == NULL) {
        return false;
    }

    const uint64_t distance_numerator =
        (uint64_t)echo_pulse_us * 343U;
    const uint32_t measured_distance_mm =
        (uint32_t)(distance_numerator / 2000U);
    if (measured_distance_mm < 20U || measured_distance_mm > 4000U) {
        return false;
    }

    *distance_mm = measured_distance_mm;
    return true;
}
