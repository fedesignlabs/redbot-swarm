#include "redbot/obstacle_guard.h"

#include <math.h>
#include <stddef.h>

enum {
    MIN_VALID_RANGE_MM = 20,
    MAX_VALID_RANGE_MM = 4000,
};

bool redbot_obstacle_guard_init(
    redbot_obstacle_guard_t *guard,
    uint16_t slow_start_mm,
    uint16_t stop_mm,
    uint16_t resume_mm,
    uint32_t max_range_age_ms
) {
    if (guard == NULL || slow_start_mm <= resume_mm ||
        resume_mm <= stop_mm || max_range_age_ms == 0U) {
        return false;
    }

    *guard = (redbot_obstacle_guard_t) {
        .slow_start_mm = slow_start_mm,
        .stop_mm = stop_mm,
        .resume_mm = resume_mm,
        .max_range_age_ms = max_range_age_ms,
        .stopped = true,
    };
    return true;
}

bool redbot_obstacle_guard_apply(
    redbot_obstacle_guard_t *guard,
    float requested_left_rad_s,
    float requested_right_rad_s,
    bool range_valid,
    uint16_t range_mm,
    uint32_t range_age_ms,
    float *safe_left_rad_s,
    float *safe_right_rad_s
) {
    if (guard == NULL || safe_left_rad_s == NULL ||
        safe_right_rad_s == NULL ||
        !isfinite(requested_left_rad_s) ||
        !isfinite(requested_right_rad_s)) {
        return false;
    }

    const bool fresh_range = range_valid &&
        range_mm >= MIN_VALID_RANGE_MM &&
        range_mm <= MAX_VALID_RANGE_MM &&
        range_age_ms <= guard->max_range_age_ms;
    if (!fresh_range || range_mm <= guard->stop_mm) {
        guard->stopped = true;
    } else if (range_mm >= guard->resume_mm) {
        guard->stopped = false;
    }

    float forward_scale = 0.0f;
    if (fresh_range && !guard->stopped) {
        if (range_mm >= guard->slow_start_mm) {
            forward_scale = 1.0f;
        } else {
            forward_scale = (float)(range_mm - guard->stop_mm) /
                (float)(guard->slow_start_mm - guard->stop_mm);
        }
    }

    *safe_left_rad_s = requested_left_rad_s > 0.0f
        ? requested_left_rad_s * forward_scale
        : requested_left_rad_s;
    *safe_right_rad_s = requested_right_rad_s > 0.0f
        ? requested_right_rad_s * forward_scale
        : requested_right_rad_s;
    return true;
}
