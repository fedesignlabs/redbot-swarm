#ifndef REDBOT_SIM_FREERTOS_CONFIG_H
#define REDBOT_SIM_FREERTOS_CONFIG_H

#include "../pico2_controller/FreeRTOSConfig.h"

// The simulated interrupts run from the tick hook.
#undef configUSE_TICK_HOOK
#define configUSE_TICK_HOOK 1
#undef configUSE_IDLE_HOOK
#define configUSE_IDLE_HOOK 1
#define INCLUDE_xTaskGetCurrentTaskHandle 1

#endif
