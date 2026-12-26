#ifndef QUADRATURE_ENCODER_H
#define QUADRATURE_ENCODER_H

#include "hardware/pio.h"

#include <stdint.h>

typedef struct {
    PIO pio;
    uint sm;
    uint32_t baseline;
} quadrature_encoder_t;

// Needs a PIO block with no other program loaded.
void quadrature_encoder_init(
    quadrature_encoder_t *encoder, PIO pio, uint pin_a, uint pin_b
);
// Edges since initialization, wrapping at 32 bits.
int32_t quadrature_encoder_read(const quadrature_encoder_t *encoder);

#endif
