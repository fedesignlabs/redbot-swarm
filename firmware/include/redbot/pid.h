#ifndef REDBOT_PID_H
#define REDBOT_PID_H

#include <stdbool.h>

typedef struct {
    float kp;
    float ki;
    float kd;
    float integral;
    float previous_error;
    float output_min;
    float output_max;
    bool initialized;
} redbot_pid_t;

/* Gains must be finite and non-negative; correct reversed actuator polarity in
 * the I/O layer rather than with negative gains. */
bool redbot_pid_init(
    redbot_pid_t *pid,
    float kp,
    float ki,
    float kd,
    float output_min,
    float output_max
);
bool redbot_pid_step(
    redbot_pid_t *pid,
    float setpoint,
    float measurement,
    float dt_seconds,
    float *output
);

#endif
