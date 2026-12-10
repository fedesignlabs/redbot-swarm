#ifndef REDBOT_LED_COMMAND_PROTOCOL_H
#define REDBOT_LED_COMMAND_PROTOCOL_H

#include <stdbool.h>
#include <stdint.h>

typedef struct {
    uint8_t left_a;
    uint8_t left_b;
    uint8_t right_a;
    uint8_t right_b;
} redbot_led_levels_t;

bool redbot_led_command_parse(
    const char *frame,
    redbot_led_levels_t *levels
);

#endif
