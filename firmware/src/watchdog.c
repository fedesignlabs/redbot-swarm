#include "redbot/watchdog.h"

bool redbot_watchdog_init(redbot_watchdog_t *watchdog, uint32_t timeout_ms) {
    if (watchdog == 0 || timeout_ms == 0) {
        return false;
    }

    watchdog->last_command_ms = 0;
    watchdog->timeout_ms = timeout_ms;
    watchdog->has_command = false;
    return true;
}

bool redbot_watchdog_refresh(redbot_watchdog_t *watchdog, uint32_t now_ms) {
    if (watchdog == 0) {
        return false;
    }

    watchdog->last_command_ms = now_ms;
    watchdog->has_command = true;
    return true;
}

bool redbot_watchdog_expired(
    const redbot_watchdog_t *watchdog,
    uint32_t now_ms,
    bool *expired
) {
    if (watchdog == 0 || expired == 0) {
        return false;
    }

    *expired = !watchdog->has_command ||
        (uint32_t)(now_ms - watchdog->last_command_ms) >= watchdog->timeout_ms;
    return true;
}
