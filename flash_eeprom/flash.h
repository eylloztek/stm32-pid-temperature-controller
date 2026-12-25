#ifndef __MAIN_APP_H
#define __MAIN_APP_H


#include <stdint.h>
#include <stdbool.h>
#include <string.h>
#include <stddef.h>
#include "main.h"
#include "syn_defs.h"
#include "syntropic.h"
#include "flash.h"


/* Base address of the Flash sectors */
#define ADDR_FLASH_SECTOR_0     ((uint32_t)0x08000000) /* Base address of Sector 0, 16 Kbytes */
#define ADDR_FLASH_SECTOR_1     ((uint32_t)0x08004000) /* Base address of Sector 1, 16 Kbytes */
#define ADDR_FLASH_SECTOR_2     ((uint32_t)0x08008000) /* Base address of Sector 2, 16 Kbytes */
#define ADDR_FLASH_SECTOR_3     ((uint32_t)0x0800C000) /* Base address of Sector 3, 16 Kbytes */
#define ADDR_FLASH_SECTOR_4     ((uint32_t)0x08010000) /* Base address of Sector 4, 64 Kbytes */
#define ADDR_FLASH_SECTOR_5     ((uint32_t)0x08020000) /* Base address of Sector 5, 128 Kbytes */
#define ADDR_FLASH_SECTOR_6     ((uint32_t)0x08040000) /* Base address of Sector 6, 128 Kbytes */
#define ADDR_FLASH_SECTOR_7     ((uint32_t)0x08060000) /* Base address of Sector 7, 128 Kbytes */


void stm32F446_flash_test(void);

/**
 * @brief Write Flash using 8-bit Byte Mode (FLASH_TYPEPROGRAM_BYTE).
 */
SYN_Status syn_port_flash_write_byte(uint32_t addr, const void *buf, size_t len);

/**
 * @brief Write Flash using 16-bit Halfword Mode (FLASH_TYPEPROGRAM_HALFWORD).
 */
SYN_Status syn_port_flash_write_halfword(uint32_t addr, const void *buf, size_t len);

/**
 * @brief Write Flash using 32-bit Word Mode (FLASH_TYPEPROGRAM_WORD).
 */
SYN_Status syn_port_flash_write_word(uint32_t addr, const void *buf, size_t len);

/**
 * @brief Write Flash using 64-bit Doubleword Mode (FLASH_TYPEPROGRAM_DOUBLEWORD).
 */
SYN_Status syn_port_flash_write_doubleword(uint32_t addr, const void *buf, size_t len);


uint32_t get_stm32f446_sector(uint32_t addr);

/**
 * @brief Erase a flash sector.
 *
 * @param addr  Start address of the sector (must be sector-aligned).
 * @return SYN_OK on success.
 */
SYN_Status syn_port_flash_erase(uint32_t addr);

/**
 * @brief Read from flash.
 *
 * @param addr  Source address in flash.
 * @param buf   Destination buffer.
 * @param len   Number of bytes to read.
 * @return SYN_OK on success.
 */
SYN_Status syn_port_flash_read(uint32_t addr, void *buf, size_t len);

/**
 * @brief Write to flash.
 *
 * Flash must be erased before writing (writes can only clear bits).
 * The implementation should handle any alignment requirements.
 *
 * @param addr  Destination address in flash.
 * @param buf   Source data.
 * @param len   Number of bytes to write.
 * @return SYN_OK on success.
 */
SYN_Status syn_port_flash_write(uint32_t addr, const void *buf, size_t len);

/**
 * @brief Get the sector size for the given address.
 *
 * @param addr  Address within the sector.
 * @return Sector size in bytes.
 */
uint32_t syn_port_flash_sector_size(uint32_t addr);



#endif

