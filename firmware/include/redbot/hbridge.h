#ifndef REDBOT_HBRIDGE_H
#define REDBOT_HBRIDGE_H

#include <stdbool.h>

/*
 * Maps a signed command in [-1, 1] to one two-input H-bridge channel:
 *   command > 0  -> A=1, B=0, duty=|command|  (forward)
 *   command < 0  -> A=0, B=1, duty=|command|  (reverse)
 *   command == 0 -> A=0, B=0, duty=0          (both inputs low)
 *
 * The Pico's L298N adapter applies pwm_duty to the channel enable pin and
 * input_a/input_b to its two direction pins. With enable low, the L298N
 * outputs are disabled. This mapping never requests brake (A=1, B=1); verify
 * the exact module's enable wiring and truth table against its datasheet.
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

/*
 * Converts an open-loop wheel-speed target into normalized motor effort.
 * The full-scale target maps to full duty; larger targets are saturated.
 */
bool redbot_hbridge_normalize_wheel_target(
    float wheel_rad_s,
    float full_scale_rad_s,
    float *command
);

#endif
