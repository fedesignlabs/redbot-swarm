#ifndef REDBOT_OBSTACLE_GUARD_H
#define REDBOT_OBSTACLE_GUARD_H

#include <stdbool.h>
#include <stdint.h>

typedef struct {
    uint16_t slow_start_mm;
    uint16_t stop_mm;
    uint16_t resume_mm;
    uint32_t max_range_age_ms;
    bool stopped;
} redbot_obstacle_guard_t;

bool redbot_obstacle_guard_init(
    redbot_obstacle_guard_t *guard,
    uint16_t slow_start_mm,
    uint16_t stop_mm,
    uint16_t resume_mm,
    uint32_t max_range_age_ms
);

bool redbot_obstacle_guard_apply(
    redbot_obstacle_guard_t *guard,
    float requested_left_rad_s,
    float requested_right_rad_s,
    bool range_valid,
    uint16_t range_mm,
    uint32_t range_age_ms,
    float *safe_left_rad_s,
    float *safe_right_rad_s
);

#endif
