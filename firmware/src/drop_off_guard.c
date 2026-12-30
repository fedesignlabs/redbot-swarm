#include "redbot/drop_off_guard.h"

#include <math.h>
#include <stddef.h>

bool redbot_drop_off_guard_init(
    redbot_drop_off_guard_t *guard,
    uint32_t max_sample_age_ms,
    uint32_t clear_ms
) {
    if (guard == NULL || max_sample_age_ms == 0U || clear_ms == 0U) {
        return false;
    }

    *guard = (redbot_drop_off_guard_t) {
        .max_sample_age_ms = max_sample_age_ms,
        .clear_ms = clear_ms,
        .blocked = true,
        .clear_pending = false,
        .clear_since_ms = 0U,
        .forward_latched = false,
    };
    return true;
}

bool redbot_drop_off_guard_apply(
    redbot_drop_off_guard_t *guard,
    float requested_left_rad_s,
    float requested_right_rad_s,
    const redbot_drop_off_sample_t *sample,
    uint32_t now_ms,
    float *safe_left_rad_s,
    float *safe_right_rad_s
) {
    if (guard == NULL || sample == NULL ||
        safe_left_rad_s == NULL || safe_right_rad_s == NULL ||
        !isfinite(requested_left_rad_s) ||
        !isfinite(requested_right_rad_s)) {
        return false;
    }

    const bool mask_valid =
        (sample->drop_mask & (uint8_t)(~REDBOT_DROP_OFF_MASK)) == 0U;
    const bool detected_drop = sample->valid && mask_valid &&
        (sample->drop_mask & (uint8_t)REDBOT_DROP_OFF_MASK) != 0U;
    const bool sample_invalid = !sample->valid || !mask_valid ||
        sample->sample_age_ms > guard->max_sample_age_ms;
    if (detected_drop) {
        guard->blocked = true;
        guard->clear_pending = false;
        guard->forward_latched = true;
    } else if (sample_invalid) {
        guard->blocked = true;
        guard->clear_pending = false;
    } else if (guard->forward_latched &&
               requested_left_rad_s <= 0.0f &&
               requested_right_rad_s <= 0.0f) {
        // Releasing the forward request clears the latch so a new forward
        // command may proceed once the floor has been clear long enough.
        guard->forward_latched = false;
        guard->clear_pending = false;
    }
    if (!guard->forward_latched && guard->blocked &&
        !detected_drop && !sample_invalid) {
        if (!guard->clear_pending) {
            guard->clear_pending = true;
            guard->clear_since_ms = now_ms;
        } else if (now_ms - guard->clear_since_ms >= guard->clear_ms) {
            guard->blocked = false;
            guard->clear_pending = false;
        }
    }

    *safe_left_rad_s = guard->blocked && requested_left_rad_s > 0.0f
        ? 0.0f : requested_left_rad_s;
    *safe_right_rad_s = guard->blocked && requested_right_rad_s > 0.0f
        ? 0.0f : requested_right_rad_s;
    return true;
}

bool redbot_drop_off_guard_blocked(const redbot_drop_off_guard_t *guard) {
    return guard != NULL && guard->blocked;
}
