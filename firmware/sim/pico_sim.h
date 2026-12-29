#ifndef REDBOT_PICO_SIM_H
#define REDBOT_PICO_SIM_H

#include "FreeRTOS.h"

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

// The tick handler already switches tasks after the hook returns.
#undef portYIELD_FROM_ISR
#define portYIELD_FROM_ISR(woken) ((void)(woken))

typedef unsigned int uint;
typedef uint64_t absolute_time_t;

uint32_t time_us_32(void);
absolute_time_t get_absolute_time(void);
uint32_t to_ms_since_boot(absolute_time_t time);
void busy_wait_us_32(uint32_t duration_us);
void tight_loop_contents(void);
uint32_t save_and_disable_interrupts(void);
uint64_t get_rand_64(void);

enum { GPIO_IN = 0, GPIO_OUT = 1 };
enum { GPIO_IRQ_EDGE_FALL = 0x4, GPIO_IRQ_EDGE_RISE = 0x8 };
typedef enum {
    GPIO_FUNC_UART = 2,
    GPIO_FUNC_I2C = 3,
    GPIO_FUNC_PWM = 4,
    GPIO_FUNC_SIO = 5,
} gpio_function_t;
typedef void (*gpio_irq_callback_t)(uint gpio, uint32_t events);

void gpio_init(uint gpio);
void gpio_set_dir(uint gpio, bool out);
void gpio_set_function(uint gpio, gpio_function_t function);
void gpio_pull_up(uint gpio);
void gpio_pull_down(uint gpio);
void gpio_put(uint gpio, bool value);
bool gpio_get(uint gpio);
void gpio_set_irq_callback(gpio_irq_callback_t callback);
void gpio_set_irq_enabled(uint gpio, uint32_t events, bool enabled);
void gpio_acknowledge_irq(uint gpio, uint32_t events);

enum { UART1_IRQ, IO_IRQ_BANK0, SIM_IRQ_COUNT };
enum { PICO_DEFAULT_IRQ_PRIORITY = 0x80 };
typedef void (*irq_handler_t)(void);

void irq_set_exclusive_handler(uint irq, irq_handler_t handler);
void irq_set_priority(uint irq, uint8_t priority);
void irq_set_enabled(uint irq, bool enabled);

enum { NUM_PWM_SLICES = 12 };
typedef struct {
    uint16_t wrap;
} pwm_config;

pwm_config pwm_get_default_config(void);
void pwm_config_set_wrap(pwm_config *config, uint16_t wrap);
void pwm_config_set_clkdiv(pwm_config *config, float divider);
uint pwm_gpio_to_slice_num(uint gpio);
void pwm_init(uint slice, pwm_config *config, bool start);
void pwm_set_enabled(uint slice, bool enabled);
void pwm_set_gpio_level(uint gpio, uint16_t level);

typedef struct uart_inst uart_inst_t;
extern uart_inst_t *const uart0;
extern uart_inst_t *const uart1;
typedef enum { UART_PARITY_NONE } uart_parity_t;
#define UART_FUNCSEL_NUM(uart, gpio) GPIO_FUNC_UART

uint uart_init(uart_inst_t *uart, uint baudrate);
void uart_set_format(uart_inst_t *uart, uint data_bits, uint stop_bits,
                     uart_parity_t parity);
void uart_set_irq_enables(uart_inst_t *uart, bool rx, bool tx);
bool uart_is_readable(uart_inst_t *uart);
bool uart_is_writable(uart_inst_t *uart);
char uart_getc(uart_inst_t *uart);
void uart_putc_raw(uart_inst_t *uart, char value);
void uart_puts(uart_inst_t *uart, const char *text);
void uart_write_blocking(uart_inst_t *uart, const uint8_t *data, size_t length);

typedef struct pio_inst *PIO;
#define pio0 ((PIO)NULL)
#define pio1 ((PIO)NULL)

typedef struct i2c_inst i2c_inst_t;
extern i2c_inst_t *const i2c1;

uint i2c_init(i2c_inst_t *i2c, uint baudrate);
int i2c_write_timeout_us(i2c_inst_t *i2c, uint8_t address, const uint8_t *data,
                         size_t length, bool nostop, uint timeout_us);
int i2c_read_timeout_us(i2c_inst_t *i2c, uint8_t address, uint8_t *data,
                        size_t length, bool nostop, uint timeout_us);

typedef struct {
    uint32_t scratch[8];
} watchdog_hw_t;
extern watchdog_hw_t *const watchdog_hw;

void watchdog_enable(uint32_t delay_ms, bool pause_on_debug);
void watchdog_disable(void);
void watchdog_update(void);
bool watchdog_enable_caused_reboot(void);

#endif
