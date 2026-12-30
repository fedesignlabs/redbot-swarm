#ifndef MCP23017_H
#define MCP23017_H

#include <stdbool.h>
#include <stdint.h>

typedef struct {
    bool (*read)(uint8_t reg, uint8_t *value);
    bool (*write)(uint8_t reg, uint8_t value);
} mcp23017_bus_t;

// GPA0, GPA1, and GPA2 are the left, center, and right drop-off inputs.
#define MCP23017_CLIFF_MASK 0x07U

// Configures GPA0-GPA2 as inputs with internal pull-ups. A sensor output that
// is high (or a disconnected wire pulled high) reports a drop as bit 1.
bool mcp23017_initialize(const mcp23017_bus_t *bus);

// Returns the drop-off mask, with bits 0-2 set when the floor is not seen.
// Fails if the expander lost its configuration.
bool mcp23017_read(const mcp23017_bus_t *bus, uint8_t *drop_mask);

#endif
