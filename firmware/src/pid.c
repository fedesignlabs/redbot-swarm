#include "redbot/pid.h"

#include <math.h>

static bool is_valid_gain(float gain) {
    return isfinite(gain) && gain >= 0.0f;
}

bool redbot_pid_init(
    redbot_pid_t *pid,
    float kp,
    float ki,
    float kd,
    float output_min,
    float output_max
) {
    if (pid == 0 ||
        !is_valid_gain(kp) ||
        !is_valid_gain(ki) ||
        !is_valid_gain(kd) ||
        !isfinite(output_min) ||
        !isfinite(output_max) ||
        output_min >= output_max) {
        return false;
    }

    pid->kp = kp;
    pid->ki = ki;
    pid->kd = kd;
    pid->integral = 0.0f;
    pid->previous_error = 0.0f;
    pid->output_min = output_min;
    pid->output_max = output_max;
    pid->initialized = false;
    return true;
}

bool redbot_pid_step(
    redbot_pid_t *pid,
    float setpoint,
    float measurement,
    float dt_seconds,
    float *output
) {
    if (pid == 0 ||
        output == 0 ||
        !isfinite(setpoint) ||
        !isfinite(measurement) ||
        !isfinite(dt_seconds) ||
        dt_seconds <= 0.0f) {
        return false;
    }

    const float error = setpoint - measurement;
    const float derivative = pid->initialized
        ? (error - pid->previous_error) / dt_seconds
        : 0.0f;
    float candidate_integral = pid->integral + error * dt_seconds;
    float unconstrained = pid->kp * error +
        pid->ki * candidate_integral +
        pid->kd * derivative;

    if (!isfinite(error) ||
        !isfinite(derivative) ||
        !isfinite(candidate_integral) ||
        !isfinite(unconstrained)) {
        return false;
    }

    if ((unconstrained > pid->output_max && error > 0.0f) ||
        (unconstrained < pid->output_min && error < 0.0f)) {
        candidate_integral = pid->integral;
        unconstrained = pid->kp * error +
            pid->ki * candidate_integral +
            pid->kd * derivative;
    }

    if (!isfinite(unconstrained)) {
        return false;
    }

    if (unconstrained > pid->output_max) {
        unconstrained = pid->output_max;
    } else if (unconstrained < pid->output_min) {
        unconstrained = pid->output_min;
    }

    pid->integral = candidate_integral;
    pid->previous_error = error;
    pid->initialized = true;
    *output = unconstrained;
    return true;
}
