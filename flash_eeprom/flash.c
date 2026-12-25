#include "flash.h"


/* ── STM32 HAL Flash Programming Size Modes (BYTE, HALFWORD, WORD, DOUBLEWORD) ─ */

/**
 * @brief Write Flash using 8-bit Byte Mode (FLASH_TYPEPROGRAM_BYTE).
 */
SYN_Status syn_port_flash_write_byte(uint32_t addr, const void *buf, size_t len)
{
    if (buf == NULL) return SYN_INVALID_PARAM;

    HAL_FLASH_Unlock();
    const uint8_t *data = (const uint8_t *)buf;

    for (size_t i = 0U; i < len; i++) {
        if (HAL_FLASH_Program(FLASH_TYPEPROGRAM_BYTE, addr + i, (uint64_t)data[i]) != HAL_OK) {
            HAL_FLASH_Lock();
            return SYN_ERROR;
        }
    }

    HAL_FLASH_Lock();
    return SYN_OK;
}



/**
 * @brief Write Flash using 16-bit Halfword Mode (FLASH_TYPEPROGRAM_HALFWORD).
 */
SYN_Status syn_port_flash_write_halfword(uint32_t addr, const void *buf, size_t len)
{
    if (buf == NULL) return SYN_INVALID_PARAM;

    HAL_FLASH_Unlock();
    const uint8_t *data = (const uint8_t *)buf;
    size_t i = 0U;

    /* Write 16-bit halfword chunks */
    while (i + 2U <= len) {
        uint16_t halfword_val;
        memcpy(&halfword_val, &data[i], 2U);
        if (HAL_FLASH_Program(FLASH_TYPEPROGRAM_HALFWORD, addr + i, (uint64_t)halfword_val) != HAL_OK) {
            HAL_FLASH_Lock();
            return SYN_ERROR;
        }
        i += 2U;
    }

    /* Write trailing byte if length is odd */
    if (i < len) {
        uint16_t halfword_val = 0xFF00U | data[i];
        if (HAL_FLASH_Program(FLASH_TYPEPROGRAM_HALFWORD, addr + i, (uint64_t)halfword_val) != HAL_OK) {
            HAL_FLASH_Lock();
            return SYN_ERROR;
        }
    }

    HAL_FLASH_Lock();
    return SYN_OK;
}


/**
 * @brief Write Flash using 32-bit Word Mode (FLASH_TYPEPROGRAM_WORD).
 */
SYN_Status syn_port_flash_write_word(uint32_t addr, const void *buf, size_t len)
{
    if (buf == NULL) return SYN_INVALID_PARAM;

    HAL_FLASH_Unlock();
    const uint8_t *data = (const uint8_t *)buf;
    size_t i = 0U;

    /* Write 32-bit word chunks */
    while (i + 4U <= len) {
        uint32_t word_val;
        memcpy(&word_val, &data[i], 4U);
        if (HAL_FLASH_Program(FLASH_TYPEPROGRAM_WORD, addr + i, (uint64_t)word_val) != HAL_OK) {
            HAL_FLASH_Lock();
            return SYN_ERROR;
        }
        i += 4U;
    }

    /* Write trailing bytes */
    if (i < len) {
        uint32_t word_val = 0xFFFFFFFFU;
        memcpy(&word_val, &data[i], len - i);
        if (HAL_FLASH_Program(FLASH_TYPEPROGRAM_WORD, addr + i, (uint64_t)word_val) != HAL_OK) {
            HAL_FLASH_Lock();
            return SYN_ERROR;
        }
    }

    HAL_FLASH_Lock();
    return SYN_OK;
}


/**
 * @brief Write Flash using 64-bit Doubleword Mode (FLASH_TYPEPROGRAM_DOUBLEWORD).
 */
SYN_Status syn_port_flash_write_doubleword(uint32_t addr, const void *buf, size_t len)
{
    if (buf == NULL) return SYN_INVALID_PARAM;

    HAL_FLASH_Unlock();
    const uint8_t *data = (const uint8_t *)buf;
    size_t i = 0U;

    /* Write 64-bit doubleword chunks */
    while (i + 8U <= len) {
        uint64_t dword_val;
        memcpy(&dword_val, &data[i], 8U);
        if (HAL_FLASH_Program(FLASH_TYPEPROGRAM_DOUBLEWORD, addr + i, dword_val) != HAL_OK) {
            HAL_FLASH_Lock();
            return SYN_ERROR;
        }
        i += 8U;
    }

    /* Write trailing bytes */
    if (i < len) {
        uint64_t dword_val = 0xFFFFFFFFFFFFFFFFULL;
        memcpy(&dword_val, &data[i], len - i);
        if (HAL_FLASH_Program(FLASH_TYPEPROGRAM_DOUBLEWORD, addr + i, dword_val) != HAL_OK) {
            HAL_FLASH_Lock();
            return SYN_ERROR;
        }
    }

    HAL_FLASH_Lock();
    return SYN_OK;
}


/* ── STM32 HAL Flash Programming Size Modes (BYTE, HALFWORD, WORD, DOUBLEWORD) ─ */

/* ── Sector / Page Size ─────────────────────────────────────────────────── */
uint32_t get_stm32f446_sector(uint32_t addr)
{
    /* Single Bank Organization (1 Mbyte) */
    if (addr < 0x08004000U) return FLASH_SECTOR_0; /* 16 KB  */
    if (addr < 0x08008000U) return FLASH_SECTOR_1; /* 16 KB  */
    if (addr < 0x0800C000U) return FLASH_SECTOR_2; /* 16 KB  */
    if (addr < 0x08010000U) return FLASH_SECTOR_3; /* 16 KB  */
    if (addr < 0x08020000U) return FLASH_SECTOR_4; /* 64 KB  */
    if (addr < 0x08040000U) return FLASH_SECTOR_5; /* 128 KB */
    if (addr < 0x08060000U) return FLASH_SECTOR_6; /* 128 KB */
    return FLASH_SECTOR_7;                         /* 128 KB */
}

/* ── 1. Flash Porting Adapter for STM32F767 HAL ────────────────────────────── */

SYN_Status syn_port_flash_read(uint32_t addr, void *buf, size_t len)
{
    if (buf == NULL) return SYN_INVALID_PARAM;
    memcpy(buf, (const void *)addr, len);
    return SYN_OK;
}

SYN_Status syn_port_flash_write(uint32_t addr, const void *buf, size_t len)
{
/*
	// if you write Byte 8 bit 
	return (syn_port_flash_write_byte(addr, buf, len) == SYN_OK) ? SYN_OK : SYN_ERROR;
*/
/*
	// if you write halfword 16 bit
    return (syn_port_flash_write_halfword(addr, buf, len) == SYN_OK) ? SYN_OK : SYN_ERROR;
*/
/*
	// if you write word 32 bit 
	return (syn_port_flash_write_word(addr, buf, len) == SYN_OK) ? SYN_OK : SYN_ERROR;
*/
	// if you write doubleword 64 bit  
	return (syn_port_flash_write_doubleword(addr, buf, len) == SYN_OK) ? SYN_OK : SYN_ERROR;
}


uint32_t syn_port_flash_sector_size(uint32_t addr)
{
    (void)addr;
    return 128U * 1024U; /* 128 KB Sector 5/6/7 size on STM32F446 */
}


/* ── Page Erase ─────────────────────────────────────────────────────────── */

SYN_Status syn_port_flash_erase(uint32_t addr)
{
    uint32_t sector = syn_port_flash_sector_size(addr);
    FLASH_EraseInitTypeDef erase_init = 
	{
        .TypeErase = FLASH_TYPEERASE_SECTORS,
        .Sector = sector,
        .NbSectors = 1,
        .VoltageRange = FLASH_VOLTAGE_RANGE_3
    };
    uint32_t sector_error = 0;
    
    HAL_FLASH_Unlock();
    HAL_StatusTypeDef status = HAL_FLASHEx_Erase(&erase_init, &sector_error);
    HAL_FLASH_Lock();
    
    return (status == HAL_OK) ? SYN_OK : SYN_ERROR;
}


/* ── STM32 Flash demo test ─ */
typedef struct {
	uint16_t brightness;
	int16_t  offset;
	uint8_t  mode;
} MyParams;
static SYN_ParamStore store;
static MyParams params;

#define FLASH_PARAM_START    0x08020000U     /* 0x08020000  Sector 5*/

void stm32F446_flash_test(void)
{
    /* 1. Initialize with 3 pages (128 KB each = 384 KB total)--128 KB Sector 5/6/7 size on STM32F446 */
    syn_param_init(&store, FLASH_PARAM_START, 3, sizeof(MyParams));

    /* 2. Load latest parameter record or defaults */
    syn_param_load(&store, &params);
    printf("Loaded -> brightness: %d, offset: %d, mode: %d\r\n",
           params.brightness, params.offset, params.mode);

    params.brightness++;
    params.offset++;
    params.mode++;

    /* 3. Save to next slot */
    SYN_Status status = syn_param_save(&store, &params);
    if (status == SYN_OK) {
        print_flash_status(&store);
    } else {
        printf("Save failed with status: %d\r\n", status);
    }
}




