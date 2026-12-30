#include "mcp23017.h"

#include <stddef.h>

enum {
    REG_IODIRA = 0x00,
    REG_IPOLA = 0x02,
    REG_IOCON = 0x0a,
    REG_GPPUA = 0x0c,
    REG_GPIOA = 0x12,
    IODIRA_VALUE = 0xff,
    IPOLA_VALUE = 0x00,
    // BANK=0 and sequential operation.
    IOCON_VALUE = 0x00,
    GPPUA_VALUE = 0x07,
};

bool mcp23017_initialize(const mcp23017_bus_t *bus) {
    return bus != NULL && bus->read != NULL && bus->write != NULL &&
           bus->write(REG_IOCON, IOCON_VALUE) &&
           bus->write(REG_IODIRA, IODIRA_VALUE) &&
           bus->write(REG_IPOLA, IPOLA_VALUE) &&
           bus->write(REG_GPPUA, GPPUA_VALUE);
}

bool mcp23017_read(const mcp23017_bus_t *bus, uint8_t *drop_mask) {
    uint8_t iodira;
    uint8_t gppua;
    uint8_t gpio;
    // A changed configuration means the expander lost power and was reset.
    if (bus == NULL || bus->read == NULL || drop_mask == NULL ||
        !bus->read(REG_IODIRA, &iodira) || iodira != IODIRA_VALUE ||
        !bus->read(REG_GPPUA, &gppua) || gppua != GPPUA_VALUE ||
        !bus->read(REG_GPIOA, &gpio)) {
        return false;
    }
    *drop_mask = (uint8_t)(gpio & MCP23017_CLIFF_MASK);
    return true;
}
