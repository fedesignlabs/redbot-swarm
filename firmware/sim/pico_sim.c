#define _GNU_SOURCE
#include "pico_sim.h"
#include "quadrature_encoder.h"
#include "redbot/board_pins.h"

#include <errno.h>
#include <fcntl.h>
#include <signal.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mman.h>
#include <sys/random.h>
#include <time.h>
#include <unistd.h>

enum {
    GPIO_COUNT = 30,
    ECHO_DELAY_US = 500,
    MPU6050_ADDRESS = 0x68,
    MPU6050_DATA = 0x3b,
    MPU6050_DATA_END = 0x49,
    MPU6050_POWER = 0x6b,
    MPU6050_SLEEP = 0x40,
    MPU6050_IDENTITY = 0x75,
    SHT41_ADDRESS = 0x44,
    SHT41_MEASURE = 0xfd,
    SHT41_MEASURE_US = 8300,
    MCP23017_ADDRESS = 0x20,
    MCP23017_IODIRA = 0x00,
    MCP23017_GPIOA = 0x12,
};

#define WATCHDOG_RESET_ARG "--watchdog-reset"

// Shared with the test process; tests/sil/test_sil.py mirrors this layout.
typedef struct {
    int32_t range_mm; // Negative: no echo.
    int32_t inputs[GPIO_COUNT];
    int32_t outputs[GPIO_COUNT];
    int32_t imu_connected;
    int32_t imu_raw[6]; // Accelerometer x, y, z, then gyroscope x, y, z.
    int32_t sht41_connected;
    int32_t sht41_corrupt;
    int32_t sht41_raw[2]; // Temperature, humidity.
    int32_t drop_off_connected;
    int32_t drop_off_mask; // Bit 0 left, 1 center, 2 right: 1 means no floor.
    int32_t encoder_counts[2]; // Left, right quadrature edges since boot.
} sim_state_t;

struct uart_inst {
    int fd;
};
struct i2c_inst {
    int unused;
};

static struct uart_inst uart0_instance = {STDERR_FILENO};
static struct uart_inst uart1_instance = {-1};
static struct i2c_inst i2c1_instance;
static watchdog_hw_t watchdog_registers;
uart_inst_t *const uart0 = &uart0_instance;
uart_inst_t *const uart1 = &uart1_instance;
i2c_inst_t *const i2c1 = &i2c1_instance;
watchdog_hw_t *const watchdog_hw = &watchdog_registers;

static volatile sim_state_t *state;
static uint64_t boot_us;
static volatile uint64_t irq_time_us;

static gpio_function_t functions[GPIO_COUNT];
static bool gpio_levels[GPIO_COUNT];
static uint16_t pwm_levels[GPIO_COUNT];
static bool pwm_enabled[NUM_PWM_SLICES];

static irq_handler_t irq_handlers[SIM_IRQ_COUNT];
static volatile bool irq_enabled[SIM_IRQ_COUNT];
static volatile bool uart_rx_irq_enabled;
static gpio_irq_callback_t gpio_callback;
static volatile uint32_t gpio_irq_events[GPIO_COUNT];

static volatile bool echo_pending;
static volatile uint64_t echo_rise_us;
static volatile uint64_t echo_fall_us;

static uint8_t rx_buffer[64];
static size_t rx_position;
static size_t rx_length;

static uint8_t mpu6050_registers[256] = {[MPU6050_POWER] = MPU6050_SLEEP};
static uint8_t mpu6050_pointer;
static uint8_t mcp23017_registers[0x20] = {[MCP23017_IODIRA] = 0xff};
static uint8_t mcp23017_pointer;
static uint64_t sht41_ready_us;

static void mcp23017_reset(void) {
    memset(mcp23017_registers, 0, sizeof(mcp23017_registers));
    mcp23017_registers[MCP23017_IODIRA] = 0xff;
}

static volatile bool watchdog_enabled;
static volatile uint64_t watchdog_deadline_us;
static uint32_t watchdog_delay_ms;
static char *watchdog_reset_argv[5];

int redbot_controller_main(void);

static uint64_t monotonic_us(void) {
    struct timespec now;
    clock_gettime(CLOCK_MONOTONIC, &now);
    return (uint64_t)now.tv_sec * 1000000U + (uint64_t)now.tv_nsec / 1000U;
}

absolute_time_t get_absolute_time(void) {
    return irq_time_us != 0U ? irq_time_us : monotonic_us() - boot_us;
}

uint32_t time_us_32(void) {
    return (uint32_t)get_absolute_time();
}

uint32_t to_ms_since_boot(absolute_time_t time) {
    return (uint32_t)(time / 1000U);
}

void busy_wait_us_32(uint32_t duration_us) {
    const uint64_t end = get_absolute_time() + duration_us;
    while (get_absolute_time() < end) {
    }
}

void tight_loop_contents(void) {
    // A halted Pico loses incoming bytes; it does not block the sender.
    uint8_t discarded[64];
    while (read(uart1->fd, discarded, sizeof(discarded)) > 0) {
    }
    usleep(1000);
}

uint32_t save_and_disable_interrupts(void) {
    sigset_t all;
    sigfillset(&all);
    pthread_sigmask(SIG_BLOCK, &all, NULL);
    return 0;
}

uint64_t get_rand_64(void) {
    uint64_t value;
    while (getrandom(&value, sizeof(value), 0) != (ssize_t)sizeof(value)) {
    }
    return value;
}

static void update_output(uint gpio) {
    const bool pwm = functions[gpio] == GPIO_FUNC_PWM;
    state->outputs[gpio] = !pwm ? gpio_levels[gpio]
        : pwm_enabled[pwm_gpio_to_slice_num(gpio)] ? pwm_levels[gpio] : 0;
}

void gpio_init(uint gpio) {
    gpio_levels[gpio] = false;
    gpio_set_function(gpio, GPIO_FUNC_SIO);
}

void gpio_set_dir(uint gpio, bool out) {
    (void)gpio;
    (void)out;
}

void gpio_set_function(uint gpio, gpio_function_t function) {
    functions[gpio] = function;
    update_output(gpio);
}

void gpio_pull_up(uint gpio) {
    (void)gpio;
}

void gpio_pull_down(uint gpio) {
    (void)gpio;
}

void gpio_put(uint gpio, bool value) {
    const bool falling = gpio_levels[gpio] && !value;
    gpio_levels[gpio] = value;
    update_output(gpio);
    const int32_t range_mm = state->range_mm;
    if (gpio == REDBOT_PIN_RANGE_TRIGGER && falling && range_mm >= 0) {
        echo_rise_us = get_absolute_time() + ECHO_DELAY_US;
        // Round up so the driver's integer division returns range_mm.
        echo_fall_us = echo_rise_us + ((uint64_t)range_mm * 2000U + 342U) / 343U;
        echo_pending = true;
    }
}

bool gpio_get(uint gpio) {
    return state->inputs[gpio] != 0;
}

void gpio_set_irq_callback(gpio_irq_callback_t callback) {
    gpio_callback = callback;
}

void gpio_set_irq_enabled(uint gpio, uint32_t events, bool enabled) {
    if (enabled) {
        gpio_irq_events[gpio] |= events;
    } else {
        gpio_irq_events[gpio] &= ~events;
    }
}

void gpio_acknowledge_irq(uint gpio, uint32_t events) {
    (void)events;
    if (gpio == REDBOT_PIN_RANGE_ECHO) {
        echo_pending = false;
    }
}

void irq_set_exclusive_handler(uint irq, irq_handler_t handler) {
    irq_handlers[irq] = handler;
}

void irq_set_priority(uint irq, uint8_t priority) {
    (void)irq;
    (void)priority;
}

void irq_set_enabled(uint irq, bool enabled) {
    irq_enabled[irq] = enabled;
}

pwm_config pwm_get_default_config(void) {
    return (pwm_config){.wrap = UINT16_MAX};
}

void pwm_config_set_wrap(pwm_config *config, uint16_t wrap) {
    config->wrap = wrap;
}

void pwm_config_set_clkdiv(pwm_config *config, float divider) {
    (void)config;
    (void)divider;
}

uint pwm_gpio_to_slice_num(uint gpio) {
    return (gpio >> 1U) & 7U;
}

void pwm_init(uint slice, pwm_config *config, bool start) {
    (void)config;
    pwm_set_enabled(slice, start);
}

void pwm_set_enabled(uint slice, bool enabled) {
    pwm_enabled[slice] = enabled;
    for (uint gpio = 0; gpio < GPIO_COUNT; ++gpio) {
        if (pwm_gpio_to_slice_num(gpio) == slice) {
            update_output(gpio);
        }
    }
}

void pwm_set_gpio_level(uint gpio, uint16_t level) {
    pwm_levels[gpio] = level;
    update_output(gpio);
}

uint uart_init(uart_inst_t *uart, uint baudrate) {
    (void)uart;
    return baudrate;
}

void uart_set_format(uart_inst_t *uart, uint data_bits, uint stop_bits,
                     uart_parity_t parity) {
    (void)uart;
    (void)data_bits;
    (void)stop_bits;
    (void)parity;
}

void uart_set_irq_enables(uart_inst_t *uart, bool rx, bool tx) {
    (void)tx;
    if (uart == uart1) {
        uart_rx_irq_enabled = rx;
    }
}

bool uart_is_readable(uart_inst_t *uart) {
    if (rx_position == rx_length) {
        const ssize_t count = read(uart->fd, rx_buffer, sizeof(rx_buffer));
        rx_position = 0;
        rx_length = count > 0 ? (size_t)count : 0U;
    }
    return rx_position < rx_length;
}

bool uart_is_writable(uart_inst_t *uart) {
    (void)uart;
    return true;
}

char uart_getc(uart_inst_t *uart) {
    (void)uart;
    return (char)rx_buffer[rx_position++];
}

void uart_write_blocking(uart_inst_t *uart, const uint8_t *data, size_t length) {
    while (length > 0U) {
        const ssize_t count = write(uart->fd, data, length);
        if (count > 0) {
            data += count;
            length -= (size_t)count;
        } else if (errno != EINTR) {
            // Like the real wire, bytes are lost when nobody reads them.
            return;
        }
    }
}

void uart_putc_raw(uart_inst_t *uart, char value) {
    uart_write_blocking(uart, (const uint8_t *)&value, 1);
}

void uart_puts(uart_inst_t *uart, const char *text) {
    uart_write_blocking(uart, (const uint8_t *)text, strlen(text));
}

// PIO programs cannot run here; the shared state supplies the counts.
void quadrature_encoder_init(
    quadrature_encoder_t *encoder, PIO pio, uint pin_a, uint pin_b
) {
    (void)pio;
    (void)pin_b;
    // Remember which wheel this encoder belongs to in sm, as the Pico driver
    // would store its PIO state machine index there.
    encoder->sm = pin_a == REDBOT_PIN_ENCODER_LEFT_A ? 0U : 1U;
}

int32_t quadrature_encoder_read(const quadrature_encoder_t *encoder) {
    return state->encoder_counts[encoder->sm];
}

uint i2c_init(i2c_inst_t *i2c, uint baudrate) {
    (void)i2c;
    return baudrate;
}

static bool i2c_device_answers(uint8_t address) {
    if (address == MPU6050_ADDRESS) {
        if (state->imu_connected == 0) {
            // Losing power puts the sensor back to sleep.
            mpu6050_registers[MPU6050_POWER] = MPU6050_SLEEP;
        }
        return state->imu_connected != 0;
    }
    if (address == MCP23017_ADDRESS) {
        if (state->drop_off_connected == 0) {
            mcp23017_reset();
        }
        return state->drop_off_connected != 0;
    }
    return address == SHT41_ADDRESS && state->sht41_connected != 0;
}

static uint8_t mpu6050_register(uint8_t reg) {
    if (reg == MPU6050_IDENTITY) {
        return MPU6050_ADDRESS;
    }
    if (reg < MPU6050_DATA || reg >= MPU6050_DATA_END) {
        return mpu6050_registers[reg];
    }
    const int offset = reg - MPU6050_DATA;
    const int word = offset / 2;
    // Word 3 is the chip temperature, which the driver ignores.
    if (word == 3 || (mpu6050_registers[MPU6050_POWER] & MPU6050_SLEEP) != 0) {
        return 0;
    }
    const uint16_t value = (uint16_t)state->imu_raw[word < 3 ? word : word - 1];
    return (uint8_t)(offset % 2 == 0 ? value >> 8 : value);
}

static uint8_t sht41_crc(const uint8_t *data) {
    uint8_t crc = 0xff;
    for (int i = 0; i < 2; ++i) {
        crc ^= data[i];
        for (int bit = 0; bit < 8; ++bit) {
            crc = (uint8_t)((crc << 1) ^ ((crc & 0x80) != 0 ? 0x31 : 0));
        }
    }
    return crc;
}

int i2c_write_timeout_us(i2c_inst_t *i2c, uint8_t address, const uint8_t *data,
                         size_t length, bool nostop, uint timeout_us) {
    (void)i2c;
    (void)nostop;
    (void)timeout_us;
    if (!i2c_device_answers(address) || length == 0U) {
        return -1;
    }
    if (address == MPU6050_ADDRESS) {
        mpu6050_pointer = data[0];
        for (size_t i = 1; i < length; ++i) {
            mpu6050_registers[mpu6050_pointer++] = data[i];
        }
    } else if (address == MCP23017_ADDRESS) {
        mcp23017_pointer = data[0];
        for (size_t i = 1; i < length; ++i) {
            mcp23017_registers[mcp23017_pointer++ & 0x1fU] = data[i];
        }
    } else if (data[0] == SHT41_MEASURE) {
        sht41_ready_us = get_absolute_time() + SHT41_MEASURE_US;
    }
    return (int)length;
}

int i2c_read_timeout_us(i2c_inst_t *i2c, uint8_t address, uint8_t *data,
                        size_t length, bool nostop, uint timeout_us) {
    (void)i2c;
    (void)nostop;
    (void)timeout_us;
    if (!i2c_device_answers(address)) {
        return -1;
    }
    if (address == MPU6050_ADDRESS) {
        for (size_t i = 0; i < length; ++i) {
            data[i] = mpu6050_register(mpu6050_pointer++);
        }
        return (int)length;
    }
    if (address == MCP23017_ADDRESS) {
        for (size_t i = 0; i < length; ++i) {
            const uint8_t reg = mcp23017_pointer++ & 0x1fU;
            data[i] = reg == MCP23017_GPIOA
                ? (uint8_t)state->drop_off_mask
                : mcp23017_registers[reg];
        }
        return (int)length;
    }
    if (sht41_ready_us == 0U || get_absolute_time() < sht41_ready_us ||
        length != 6U) {
        return -1;
    }
    sht41_ready_us = 0;
    for (int i = 0; i < 2; ++i) {
        uint8_t *const word = &data[i * 3];
        word[0] = (uint8_t)(state->sht41_raw[i] >> 8);
        word[1] = (uint8_t)state->sht41_raw[i];
        word[2] = sht41_crc(word);
    }
    if (state->sht41_corrupt != 0) {
        data[1] ^= 1U;
    }
    return (int)length;
}

void watchdog_enable(uint32_t delay_ms, bool pause_on_debug) {
    (void)pause_on_debug;
    watchdog_delay_ms = delay_ms;
    watchdog_update();
    watchdog_enabled = true;
}

void watchdog_disable(void) {
    watchdog_enabled = false;
}

void watchdog_update(void) {
    watchdog_deadline_us = monotonic_us() + (uint64_t)watchdog_delay_ms * 1000U;
}

bool watchdog_enable_caused_reboot(void) {
    return watchdog_hw->scratch[4] != 0U;
}

static void deliver_echo_edge(uint32_t event, uint64_t time_us) {
    if (irq_enabled[IO_IRQ_BANK0] && gpio_callback != NULL &&
        (gpio_irq_events[REDBOT_PIN_RANGE_ECHO] & event) != 0U) {
        // The tick is too coarse for echo timing, so report the exact edge time.
        irq_time_us = time_us;
        gpio_callback(REDBOT_PIN_RANGE_ECHO, event);
        irq_time_us = 0;
    }
}

// The tick signal ends this sleep early; without it, idling uses a full CPU core.
void vApplicationIdleHook(void) {
    usleep(1000);
}

// Runs in a signal handler: only async-signal-safe calls are allowed here.
void vApplicationTickHook(void) {
    if (watchdog_enabled && monotonic_us() > watchdog_deadline_us) {
        static const char message[] = "SIM: hardware watchdog expired\n";
        for (uint gpio = 0; gpio < GPIO_COUNT; ++gpio) {
            state->outputs[gpio] = 0;
        }
        (void)!write(STDERR_FILENO, message, sizeof(message) - 1U);
        execv("/proc/self/exe", watchdog_reset_argv);
        _exit(1);
    }
    if (uart_rx_irq_enabled && irq_enabled[UART1_IRQ]) {
        irq_handlers[UART1_IRQ]();
    }
    if (echo_pending && get_absolute_time() >= echo_fall_us) {
        echo_pending = false;
        deliver_echo_edge(GPIO_IRQ_EDGE_RISE, echo_rise_us);
        deliver_echo_edge(GPIO_IRQ_EDGE_FALL, echo_fall_us);
    }
}

int main(int argc, char **argv) {
    const bool watchdog_reset =
        argc == 4 && strcmp(argv[3], WATCHDOG_RESET_ARG) == 0;
    if (argc != 3 && !watchdog_reset) {
        fprintf(stderr, "usage: %s UART_FD STATE_FILE\n", argv[0]);
        return 2;
    }
    watchdog_hw->scratch[4] = watchdog_reset;
    for (int i = 0; i < 3; ++i) {
        watchdog_reset_argv[i] = argv[i];
    }
    watchdog_reset_argv[3] = WATCHDOG_RESET_ARG;
    uart1_instance.fd = atoi(argv[1]);
    const int flags = fcntl(uart1_instance.fd, F_GETFL);
    if (flags < 0 || fcntl(uart1_instance.fd, F_SETFL, flags | O_NONBLOCK) < 0) {
        perror("UART_FD");
        return 2;
    }
    const int state_fd = open(argv[2], O_RDWR | O_CLOEXEC);
    if (state_fd < 0 || lseek(state_fd, 0, SEEK_END) != (off_t)sizeof(sim_state_t)) {
        fprintf(stderr, "STATE_FILE must be a %zu-byte file\n", sizeof(sim_state_t));
        return 2;
    }
    void *const mapping = mmap(NULL, sizeof(sim_state_t), PROT_READ | PROT_WRITE,
                               MAP_SHARED, state_fd, 0);
    if (mapping == MAP_FAILED) {
        perror("STATE_FILE");
        return 2;
    }
    state = mapping;
    boot_us = monotonic_us();
    return redbot_controller_main();
}
