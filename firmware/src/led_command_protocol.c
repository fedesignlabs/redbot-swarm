#include "redbot/led_command_protocol.h"

#include <stddef.h>

static bool parse_level(const char **cursor, uint8_t *level) {
    const char *character = *cursor;
    if (*character < '0' || *character > '9') {
        return false;
    }

    unsigned value = 0;
    do {
        const unsigned digit = (unsigned)(*character - '0');
        if (value > (255U - digit) / 10U) {
            return false;
        }
        value = value * 10U + digit;
        ++character;
    } while (*character >= '0' && *character <= '9');

    *level = (uint8_t)value;
    *cursor = character;
    return true;
}

bool redbot_led_command_parse(
    const char *frame,
    redbot_led_levels_t *levels
) {
    if (frame == NULL || levels == NULL ||
        frame[0] != 'L' || frame[1] != ',') {
        return false;
    }

    const char *cursor = frame + 2;
    uint8_t parsed_levels[4];
    for (size_t index = 0; index < 4; ++index) {
        if (!parse_level(&cursor, &parsed_levels[index])) {
            return false;
        }
        if (index < 3) {
            if (*cursor != ',') {
                return false;
            }
            ++cursor;
        } else if (*cursor != '\0') {
            return false;
        }
    }

    levels->left_a = parsed_levels[0];
    levels->left_b = parsed_levels[1];
    levels->right_a = parsed_levels[2];
    levels->right_b = parsed_levels[3];
    return true;
}
