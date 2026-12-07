#ifndef REDBOT_HBRIDGE_H
#define REDBOT_HBRIDGE_H

#include <stdbool.h>

typedef struct {
    bool input_a;
    bool input_b;
    float pwm_duty;
} redbot_hbridge_output_t;

bool redbot_hbridge_map_command(float command, redbot_hbridge_output_t *output);

#endif
