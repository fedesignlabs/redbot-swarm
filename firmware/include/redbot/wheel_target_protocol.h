#ifndef REDBOT_WHEEL_TARGET_PROTOCOL_H
#define REDBOT_WHEEL_TARGET_PROTOCOL_H

#include <stdbool.h>

bool redbot_wheel_target_parse(
    const char *frame,
    float *left_rad_s,
    float *right_rad_s
);

#endif
