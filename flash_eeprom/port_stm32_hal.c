/**
 * @file port_stm32_hal.c
 * @brief SyntropicOS port layer for STM32 microcontrollers using STM32Cube HAL.
 *
 * Implements the system, GPIO, and UART interfaces by wrapping the standard
 * STM32Cube HAL peripheral APIs.
 */
#include "syn_defs.h"
#include "syn_assert.h"
#include "syn_compiler.h"
#include "port_stm32_hal.h"
#include "stm32f4xx.h"
#include "stm32f4xx_hal.h"
#include <string.h>	
	




/* ── Assert Handler Fallback ────────────────────────────────────────────── */

void syn_assert_failed(const char *file, int line)
{
    (void)file;
    (void)line;
    __disable_irq();
    for (;;) {
    }
}



/* ── System Port ────────────────────────────────────────────────────────── */

static volatile uint32_t s_crit_depth = 0U;
static volatile uint32_t s_saved_primask = 0U;

void syn_port_enter_critical(void)
{
    uint32_t primask = __get_PRIMASK();
    __disable_irq();
    if (s_crit_depth == 0U) {
        s_saved_primask = primask;
    }
    s_crit_depth++;
}

void syn_port_exit_critical(void)
{
    SYN_COMPILER_BARRIER();
    if (s_crit_depth > 0U) {
        s_crit_depth--;
        if (s_crit_depth == 0U && (s_saved_primask & 1U) == 0U) {
            __enable_irq();
        }
    }
}

uint32_t syn_port_get_tick_ms(void)
{
    return HAL_GetTick();
}

uint32_t syn_port_get_tick_us(void)
{
    uint32_t load = SysTick->LOAD & 0x00FFFFFFUL;
    if (load == 0U) {
        return HAL_GetTick() * 1000U;
    }

    uint32_t ms1;
    uint32_t ms2;
    uint32_t val;
    uint32_t pend1;
    uint32_t pend2;
    do {
        ms1 = HAL_GetTick();
        pend1 = (*(volatile uint32_t *)0xE000ED04UL) & (1UL << 26);
        val = SysTick->VAL & 0x00FFFFFFUL;
        ms2 = HAL_GetTick();
        pend2 = (*(volatile uint32_t *)0xE000ED04UL) & (1UL << 26);
    } while (ms1 != ms2 || pend1 != pend2);

    if (pend1 != 0U) {
        ms1++;
    }

    uint32_t elapsed_cycles = (val == 0U || val > load) ? 0U : (load - val);
    uint32_t elapsed_us =
        (uint32_t)(((uint64_t)elapsed_cycles * 1000ULL) / ((uint64_t)load + 1ULL));
    return (ms1 * 1000U) + elapsed_us;
}

void syn_port_delay_ms(uint32_t ms)
{
    HAL_Delay(ms);
}

void syn_port_system_reset(void)
{
    NVIC_SystemReset();
    for (;;) {
    }
}


