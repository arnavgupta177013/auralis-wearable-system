/*
 * max30100_fifo.h - MAX30100 register map, configuration bytes and FIFO bookkeeping (portable C99, no I2C calls).
 * The I2C transfers live in the sketch (plain Wire calls, like the ADS1115 and MPU6500 code).
 *
 * Source: Maxim Integrated MAX30100 data sheet (analog.com), checked 2026-12-06:
 *   - FIFO: 16 samples of 4 bytes (IR MSB, IR LSB, RED MSB, RED LSB); data left-justified (MSB always bit 15).
 *   - When the FIFO is full, new samples are NOT pushed: they are lost. OVF_COUNTER (0x03) counts lost samples,
 *     saturates at 0xF and is cleared when a sample is popped.
 *   - FIFO_WR_PTR 0x02, OVF_COUNTER 0x03, FIFO_RD_PTR 0x04, FIFO_DATA 0x05 (burst reads of 0x05 do not increment the
 *     register address), MODE 0x06 (HR only = 0x02, RESET bit 6), SPO2 config 0x07 (HI_RES bit 6, SR bits 4:2,
 *     PW bits 1:0), LED config 0x09 (RED_PA 7:4, IR_PA 3:0), PART_ID 0xFF = 0x11.
 *   - Sample rates 50/100/167/200/400/600/800/1000 sps; pulse width 200/400/800/1600 us = 13/14/15/16-bit ADC.
 *   - The data sheet gives NO sample-rate accuracy: the delivered rate must be measured (ppg_frontend.h does).
 *   - ADC counts are proportional to detected light. The data sheet does not state a sign relative to blood volume;
 *     by reflectance-PPG physics more arterial blood absorbs more light, so counts FALL at systole. The pipeline
 *     inverts the IR channel (configurable). Physical polarity is NOT yet bench-verified.
 *
 * Why not MAX30100lib: its readFifoData() computes (WR_PTR - RD_PTR) & 15, which is 0 when the FIFO is exactly full,
 * so once full it never reads again (the stall seen on the bench, 2026-11-12); it also keeps OVF_COUNTER private,
 * so lost samples cannot be detected. This file reads the FIFO correctly when full and reports lost samples.
 * MAX30102 (planned custom PCB) has a different FIFO (32 samples, 18-bit, more registers): it needs its own driver
 * file feeding the same ppg_frontend.h interface. Not implemented.
 */
#ifndef AURALIS_MAX30100_FIFO_H
#define AURALIS_MAX30100_FIFO_H

#include <stdint.h>

#define MAX30100_I2C_ADDR          0x57
#define MAX30100_REG_INT_STATUS    0x00
#define MAX30100_REG_INT_ENABLE    0x01
#define MAX30100_REG_FIFO_WR_PTR   0x02
#define MAX30100_REG_OVF_COUNTER   0x03
#define MAX30100_REG_FIFO_RD_PTR   0x04
#define MAX30100_REG_FIFO_DATA     0x05
#define MAX30100_REG_MODE          0x06
#define MAX30100_REG_SPO2_CONFIG   0x07
#define MAX30100_REG_LED_CONFIG    0x09
#define MAX30100_REG_PART_ID       0xFF
#define MAX30100_PART_ID_VALUE     0x11
#define MAX30100_FIFO_DEPTH        16
#define MAX30100_OVF_SATURATED     0x0F

#define MAX30100_MODE_HR_ONLY      0x02
#define MAX30100_MODE_RESET        0x40

/* SPO2_SR codes */
#define MAX30100_SR_50   0
#define MAX30100_SR_100  1
#define MAX30100_SR_167  2
#define MAX30100_SR_200  3
/* LED_PW codes */
#define MAX30100_PW_200US  0
#define MAX30100_PW_400US  1
#define MAX30100_PW_800US  2
#define MAX30100_PW_1600US 3

static inline uint8_t max30100_spo2_config(int hi_res, uint8_t sr_code, uint8_t pw_code) {
    return (uint8_t)((hi_res ? 0x40 : 0x00) | ((sr_code & 0x7) << 2) | (pw_code & 0x3));
}
static inline uint8_t max30100_led_config(uint8_t red_pa, uint8_t ir_pa) {
    return (uint8_t)(((red_pa & 0xF) << 4) | (ir_pa & 0xF));
}
static inline float max30100_sample_rate_hz(uint8_t sr_code) {
    static const float t[8] = {50.0f, 100.0f, 167.0f, 200.0f, 400.0f, 600.0f, 800.0f, 1000.0f};
    return t[sr_code & 0x7];
}
static inline int max30100_adc_bits(uint8_t pw_code) { return 13 + (pw_code & 0x3); }
/* Largest code the ADC can deliver at this pulse width (left-justified: unused low bits are 0). */
static inline uint32_t max30100_full_scale_code(uint8_t pw_code) {
    int unused = 16 - max30100_adc_bits(pw_code);
    return 0xFFFFu & ~((1u << unused) - 1u);
}

typedef struct {
    int available;     /* samples to read now (0-16)                                              */
    int lost;          /* samples lost to overflow since the last pop (OVF_COUNTER)                 */
    int lost_unknown;  /* OVF_COUNTER saturated: at least 15 lost, true count unknown               */
} max30100_fifo_status;

/* From the three pointer registers read in one burst (0x02 WR, 0x03 OVF, 0x04 RD). WR == RD means empty, or FULL when
   samples are being lost (OVF > 0). WR == RD with OVF == 0 is ambiguous (empty, or exactly full with nothing lost
   yet) and is treated as empty; if it was full, the next poll sees OVF >= 1, reads all 16 and ppg_frontend.h discards
   them as an overflow burst (a recorded discontinuity, never wrong data). At the 20 ms poll this needs a >= 150 ms
   loop stall. The data sheet's A_FULL flag (one free slot) is not used. */
static inline max30100_fifo_status max30100_fifo_decode(uint8_t wr, uint8_t ovf, uint8_t rd) {
    max30100_fifo_status s;
    s.available = (int)((wr - rd) & (MAX30100_FIFO_DEPTH - 1));
    s.lost = (int)(ovf & 0x0F);
    s.lost_unknown = s.lost >= MAX30100_OVF_SATURATED;
    if (s.available == 0 && s.lost > 0) s.available = MAX30100_FIFO_DEPTH;
    return s;
}

/* IR word of one 4-byte FIFO sample (heart-rate mode: bytes 2-3 are zero). */
static inline uint16_t max30100_decode_ir(const uint8_t *b) { return (uint16_t)((b[0] << 8) | b[1]); }

#endif /* AURALIS_MAX30100_FIFO_H */
