#include "redbot/hbridge.h"
#include "redbot/pid.h"
#include "redbot/watchdog.h"

#include <assert.h>
#include <math.h>
#include <stddef.h>

static void test_hbridge_mapping(void) {
    redbot_hbridge_output_t output;

    assert(redbot_hbridge_map_command(0.5f, &output));
    assert(output.input_a);
    assert(!output.input_b);
    assert(output.pwm_duty == 0.5f);

    assert(redbot_hbridge_map_command(-0.25f, &output));
    assert(!output.input_a);
    assert(output.input_b);
    assert(output.pwm_duty == 0.25f);

    assert(redbot_hbridge_map_command(0.0f, &output));
    assert(!output.input_a);
    assert(!output.input_b);
    assert(output.pwm_duty == 0.0f);

    assert(!redbot_hbridge_map_command(1.01f, &output));
    assert(!redbot_hbridge_map_command(NAN, &output));
    assert(!redbot_hbridge_map_command(0.0f, NULL));
}

static void test_watchdog_expiry_and_rollover(void) {
    redbot_watchdog_t watchdog;
    bool expired;

    assert(redbot_watchdog_init(&watchdog, 300));
    assert(redbot_watchdog_expired(&watchdog, 1000, &expired));
    assert(expired);

    assert(redbot_watchdog_refresh(&watchdog, 1000));
    assert(redbot_watchdog_expired(&watchdog, 1299, &expired));
    assert(!expired);
    assert(redbot_watchdog_expired(&watchdog, 1300, &expired));
    assert(expired);

    assert(redbot_watchdog_refresh(&watchdog, UINT32_MAX - 100));
    assert(redbot_watchdog_expired(&watchdog, 100, &expired));
    assert(!expired);
    assert(redbot_watchdog_expired(&watchdog, 200, &expired));
    assert(expired);

    assert(!redbot_watchdog_refresh(NULL, 0));
    assert(!redbot_watchdog_expired(NULL, 0, &expired));
    assert(!redbot_watchdog_expired(&watchdog, 0, NULL));
}

static void test_watchdog_configuration(void) {
    redbot_watchdog_t watchdog;

    assert(!redbot_watchdog_init(&watchdog, 0));
    assert(!redbot_watchdog_init(NULL, 300));
}

static void test_pid_response_and_output_limit(void) {
    redbot_pid_t pid;
    float output;

    assert(redbot_pid_init(&pid, 0.5f, 0.0f, 0.0f, -1.0f, 1.0f));
    assert(redbot_pid_step(&pid, 2.0f, 0.0f, 0.01f, &output));
    assert(output == 1.0f);

    assert(redbot_pid_init(&pid, 0.5f, 0.0f, 0.0f, -2.0f, 2.0f));
    assert(redbot_pid_step(&pid, 2.0f, 0.0f, 0.01f, &output));
    assert(output == 1.0f);
}

static void test_pid_anti_windup_and_invalid_input(void) {
    redbot_pid_t pid;
    float output = 0.0f;

    assert(redbot_pid_init(&pid, 0.5f, 1.0f, 0.0f, -1.0f, 1.0f));
    assert(redbot_pid_step(&pid, 10.0f, 0.0f, 1.0f, &output));
    assert(output == 1.0f);
    assert(pid.integral == 0.0f);

    assert(!redbot_pid_step(&pid, 1.0f, 0.0f, 0.0f, &output));
    assert(!redbot_pid_init(&pid, 1.0f, 0.0f, 0.0f, 1.0f, -1.0f));
}

static void test_pid_integral_accumulates(void) {
    redbot_pid_t pid;
    float output;

    assert(redbot_pid_init(&pid, 0.0f, 1.0f, 0.0f, -10.0f, 10.0f));
    assert(redbot_pid_step(&pid, 1.0f, 0.0f, 0.5f, &output));
    assert(output == 0.5f);
    assert(redbot_pid_step(&pid, 1.0f, 0.0f, 0.5f, &output));
    assert(output == 1.0f);
    assert(pid.integral == 1.0f);
}

static void test_pid_negative_saturation_holds_integral(void) {
    redbot_pid_t pid;
    float output;

    assert(redbot_pid_init(&pid, 0.5f, 1.0f, 0.0f, -1.0f, 1.0f));
    assert(redbot_pid_step(&pid, -10.0f, 0.0f, 1.0f, &output));
    assert(output == -1.0f);
    assert(pid.integral == 0.0f);
}

static void test_pid_rejects_negative_gains(void) {
    redbot_pid_t pid;

    assert(!redbot_pid_init(&pid, -0.1f, 0.0f, 0.0f, -1.0f, 1.0f));
    assert(!redbot_pid_init(&pid, 0.0f, -0.1f, 0.0f, -1.0f, 1.0f));
    assert(!redbot_pid_init(&pid, 0.0f, 0.0f, -0.1f, -1.0f, 1.0f));
    assert(redbot_pid_init(&pid, 0.0f, 0.0f, 0.0f, -1.0f, 1.0f));
}

int main(void) {
    test_hbridge_mapping();
    test_watchdog_expiry_and_rollover();
    test_watchdog_configuration();
    test_pid_response_and_output_limit();
    test_pid_anti_windup_and_invalid_input();
    test_pid_integral_accumulates();
    test_pid_negative_saturation_holds_integral();
    test_pid_rejects_negative_gains();
    return 0;
}
