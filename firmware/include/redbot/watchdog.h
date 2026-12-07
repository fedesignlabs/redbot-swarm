#ifndef REDBOT_WATCHDOG_H
#define REDBOT_WATCHDOG_H

#include <stdbool.h>
#include <stdint.h>

typedef struct {
    uint32_t last_command_ms;
    uint32_t timeout_ms;
    bool has_command;
} redbot_watchdog_t;

bool redbot_watchdog_init(redbot_watchdog_t *watchdog, uint32_t timeout_ms);
bool redbot_watchdog_refresh(redbot_watchdog_t *watchdog, uint32_t now_ms);
bool redbot_watchdog_expired(
    const redbot_watchdog_t *watchdog,
    uint32_t now_ms,
    bool *expired
);

#endif
