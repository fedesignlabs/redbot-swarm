#include "redbot/wheel_target_protocol.h"

#include <math.h>
#include <stddef.h>
#include <stdlib.h>

bool redbot_wheel_target_parse(
    const char *frame,
    float *left_rad_s,
    float *right_rad_s
) {
    if (frame == NULL || left_rad_s == NULL || right_rad_s == NULL ||
        frame[0] != 'W' || frame[1] != ',') {
        return false;
    }

    const char *left_start = frame + 2;
    char *left_end = NULL;
    const float left = strtof(left_start, &left_end);
    if (left_end == left_start || *left_end != ',') {
        return false;
    }

    const char *right_start = left_end + 1;
    char *right_end = NULL;
    const float right = strtof(right_start, &right_end);
    if (right_end == right_start || *right_end != '\0' ||
        !isfinite(left) || !isfinite(right)) {
        return false;
    }

    *left_rad_s = left;
    *right_rad_s = right;
    return true;
}
