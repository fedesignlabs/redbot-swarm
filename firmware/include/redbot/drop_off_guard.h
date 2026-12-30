#ifndef REDBOT_DROP_OFF_GUARD_H
#define REDBOT_DROP_OFF_GUARD_H

#include <stdbool.h>
#include <stdint.h>

#define REDBOT_DROP_OFF_MASK 0x07U

typedef struct {
    uint32_t max_sample_age_ms;
    uint32_t clear_ms;
    bool blocked;
    bool clear_pending;
    uint32_t clear_since_ms;
    bool forward_latched;
} redbot_drop_off_guard_t;

typedef struct {
    bool valid;
    uint8_t drop_mask;
    uint32_t sample_age_ms;
} redbot_drop_off_sample_t;

bool redbot_drop_off_guard_init(
    redbot_drop_off_guard_t *guard,
    uint32_t max_sample_age_ms,
    uint32_t clear_ms
);

// Blocks forward targets when the sample is invalid, stale, or any front
// drop-off sensor reports a drop. Reverse targets pass through so the robot
// can back away. After a detected drop, forward stays latched until the wheel
// request is released (zero or reverse) and all sensors stay clear for
// clear_ms.
bool redbot_drop_off_guard_apply(
    redbot_drop_off_guard_t *guard,
    float requested_left_rad_s,
    float requested_right_rad_s,
    const redbot_drop_off_sample_t *sample,
    uint32_t now_ms,
    float *safe_left_rad_s,
    float *safe_right_rad_s
);

bool redbot_drop_off_guard_blocked(const redbot_drop_off_guard_t *guard);

#endif
