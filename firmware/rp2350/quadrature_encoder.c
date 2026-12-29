#include "quadrature_encoder.h"

#include "hardware/gpio.h"
#include "quadrature_encoder.pio.h"

#include <string.h>

// About 1.1 million samples a second at 150 MHz.
#define CLOCK_DIVIDER 10.0f

static uint32_t read_raw(const quadrature_encoder_t *encoder) {
    // The FIFO keeps its oldest counts, so discard them and wait for a new one.
    for (uint stale = pio_sm_get_rx_fifo_level(encoder->pio, encoder->sm);
         stale > 0U; --stale) {
        (void)pio_sm_get(encoder->pio, encoder->sm);
    }
    return pio_sm_get_blocking(encoder->pio, encoder->sm);
}

void quadrature_encoder_init(
    quadrature_encoder_t *encoder, PIO pio, uint pin_a, uint pin_b
) {
    uint16_t instructions[count_of(quadrature_encoder_program_instructions)];
    memcpy(instructions, quadrature_encoder_program_instructions,
           sizeof(instructions));
    instructions[quadrature_encoder_offset_skip_to_b] =
        (uint16_t)pio_encode_out(pio_null, (pin_b - pin_a) & 31U);
    pio_program_t program = quadrature_encoder_program;
    program.instructions = instructions;

    encoder->pio = pio;
    encoder->sm = (uint)pio_claim_unused_sm(pio, true);
    const uint offset = (uint)pio_add_program(pio, &program);

    const uint pins[] = {pin_a, pin_b};
    for (size_t i = 0; i < count_of(pins); ++i) {
        pio_gpio_init(pio, pins[i]);
        gpio_pull_up(pins[i]);
    }

    pio_sm_config config = quadrature_encoder_program_get_default_config(offset);
    sm_config_set_in_pins(&config, pin_a);
    sm_config_set_in_shift(&config, false, false, 32);
    sm_config_set_out_shift(&config, true, false, 32);
    sm_config_set_clkdiv(&config, CLOCK_DIVIDER);
    pio_sm_init(pio, encoder->sm, offset + quadrature_encoder_offset_sample, &config);
    pio_sm_set_enabled(pio, encoder->sm, true);

    // Y starts undefined, and the first sample can count one false edge.
    encoder->baseline = pio_sm_get_blocking(pio, encoder->sm);
}

int32_t quadrature_encoder_read(const quadrature_encoder_t *encoder) {
    return (int32_t)(read_raw(encoder) - encoder->baseline);
}
