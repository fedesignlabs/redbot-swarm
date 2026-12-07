#ifndef REDBOT_HBRIDGE_H
#define REDBOT_HBRIDGE_H

#include <stdbool.h>

/*
 * Maps a signed command in [-1, 1] to one two-input H-bridge channel:
 *   command > 0  -> A=1, B=0, duty=|command|  (forward)
 *   command < 0  -> A=0, B=1, duty=|command|  (reverse)
 *   command == 0 -> A=0, B=0, duty=0          (both inputs low)
 *
 * A=0, B=0 means coast (outputs off) on common IN1/IN2 drivers such as the
 * TB6612FNG and DRV8833. This mapping never requests brake (A=1, B=1). The
 * driver board is not yet confirmed, so verify this truth table, and how the
 * board treats the PWM pin's low phase, against its datasheet before use.
 *
 * This mapping does not control a shared enable/standby pin. If one pin gates
 * both channels, the I/O layer must manage it separately and disable it only
 * when both wheels should stop; it cannot stop one wheel independently.
 */
typedef struct {
    bool input_a;
    bool input_b;
    float pwm_duty;
} redbot_hbridge_output_t;

bool redbot_hbridge_map_command(float command, redbot_hbridge_output_t *output);

#endif
