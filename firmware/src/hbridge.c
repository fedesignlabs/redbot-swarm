#include "redbot/hbridge.h"

#include <math.h>
#include <stddef.h>

/* See hbridge.h for the input truth table and shared-enable caveats. */
bool redbot_hbridge_map_command(float command, redbot_hbridge_output_t *output) {
    if (output == NULL || !isfinite(command) || command < -1.0f || command > 1.0f) {
        return false;
    }

    output->input_a = command > 0.0f;
    output->input_b = command < 0.0f;
    output->pwm_duty = command < 0.0f ? -command : command;
    return true;
}

bool redbot_hbridge_normalize_wheel_target(
    float wheel_rad_s,
    float full_scale_rad_s,
    float *command
) {
    if (command == NULL || !isfinite(wheel_rad_s) ||
        !isfinite(full_scale_rad_s) || full_scale_rad_s <= 0.0f) {
        return false;
    }

    if (wheel_rad_s > full_scale_rad_s) {
        *command = 1.0f;
    } else if (wheel_rad_s < -full_scale_rad_s) {
        *command = -1.0f;
    } else {
        *command = wheel_rad_s / full_scale_rad_s;
    }
    return true;
}
