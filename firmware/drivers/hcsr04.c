#include "hcsr04.h"

#include <stddef.h>

bool hcsr04_pulse_to_distance_mm(
    uint32_t echo_pulse_us,
    uint32_t *distance_mm
) {
    if (echo_pulse_us == 0U || distance_mm == NULL) {
        return false;
    }

    // 343 is the speed of sound in m/s
    const uint64_t distance_numerator =
        (uint64_t)echo_pulse_us * 343U;

    // 2000U =  2 (round trip) * 1000 (mm/m)
    const uint32_t measured_distance_mm =
        (uint32_t)(distance_numerator / 2000U);

    // Check for out of range readings
    if (measured_distance_mm < 20U || measured_distance_mm > 4000U) {
        return false;
    }

    *distance_mm = measured_distance_mm;
    return true;
}
