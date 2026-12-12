/*
 * motion_sensor.h - MPU6500 / MPU6050 accelerometer driver for the calibration motion check. Plain C99, no Arduino
 * code: the sketch supplies the I2C register access (ms_hal) and the clock, so the host tests can run every path
 * against a simulated device.
 *
 * Supported devices (identified by WHO_AM_I, register 0x75, at I2C address 0x68):
 *   0x70  MPU6500  (InvenSense MPU-6500 Register Map rev 2.1: PWR_MGMT_1 resets to 0x01, i.e. awake)
 *   0x68  MPU6050  (InvenSense MPU-6000/6050 Register Map rev 4.0: PWR_MGMT_1 resets to 0x40, i.e. SLEEP)
 * The perfboard assembly manual rev P4 (p. 3 item U12, p. 7) fits a GY-521 module that may carry either device. Any
 * other identity (0x71 MPU9250, 0x73, 0x98, a clone with another ID ...) is UNSUPPORTED and never used: its register
 * map, scale and filter are not known. 0x00 / 0xFF / no acknowledge means no device.
 *
 * Configuration (both devices): device reset, then PWR_MGMT_1 = 0x01 (awake, PLL clock), CONFIG = 0x04 (DLPF 4),
 * ACCEL_CONFIG = 0x08 (+-4 g, 8192 LSB/g, self-test off). MPU6500 only: ACCEL_CONFIG2 = 0x04 (accelerometer DLPF
 * 20 Hz); the MPU6050 has no ACCEL_CONFIG2 (its accelerometer filter is CONFIG.DLPF_CFG, 21 Hz at 4). These are the
 * values the firmware used before this driver; the motion magnitude (g) given to the inference pipeline is
 * unchanged. Motion is used only for the calibration motion check; it is NOT a model feature.
 *
 * Fail-closed rules:
 *   1. Every configuration write is read back (masked to the fields written) and WHO_AM_I is read again after the
 *      reset; any mismatch, a NACK, or a different identity is a fault and the sensor is not used.
 *   2. Every sample is followed by a read of ACCEL_CONFIG: if the full-scale or self-test bits are not the configured
 *      value (the device reset itself, e.g. a supply glitch on the module: it would then report +-2 g and double every
 *      magnitude), the sample is discarded and the sensor faults.
 *   3. The full configuration (PWR_MGMT_1 including SLEEP, CONFIG, ACCEL_CONFIG, ACCEL_CONFIG2, WHO_AM_I) is verified
 *      every MS_VERIFY_MS. An MPU6050 that reset into SLEEP returns constant data that would look like stillness.
 *   4. MS_FROZEN_SAMPLES consecutive identical raw samples (all three axes, every bit) fault the sensor: a live
 *      accelerometer at 8192 LSB/g always shows noise. Up to MS_FROZEN_SAMPLES - 1 frozen samples (< 1 s) have
 *      already been delivered when this fires (documented limitation).
 *   5. MS_MAX_READ_ERRORS consecutive failed data reads fault the sensor; isolated failed reads only drop the sample.
 *   6. Recovery is attempted only for a sensor that was configured successfully at boot: non-blocking (the reset and
 *      wake waits are timed by ms_step(), never by delay()), at most every MS_RETRY_MS, and abandoned (MS_ST_LOST,
 *      until reboot) after MS_MAX_FAILED_ATTEMPTS consecutive failed attempts or if the identity changed.
 *   7. While the sensor is not READY no sample is delivered. The pipeline then sees motion blocks without samples
 *      and reports motion as unknown (warning AURALIS_CAL_WARN_MOTION_UNCHECKED) - never as "still".
 *
 * Nothing here has been run against the assembled perfboard; register behaviour is taken from the register maps.
 */
#ifndef AURALIS_MOTION_SENSOR_H
#define AURALIS_MOTION_SENSOR_H

#include <stdint.h>
#include <string.h>
#include <math.h>

#define MS_I2C_ADDR            0x68
#define MS_REG_CONFIG          0x1A
#define MS_REG_ACCEL_CONFIG    0x1C
#define MS_REG_ACCEL_CONFIG2   0x1D   /* MPU6500 only */
#define MS_REG_ACCEL_XOUT_H    0x3B
#define MS_REG_PWR_MGMT_1      0x6B
#define MS_REG_WHO_AM_I        0x75

#define MS_WHO_MPU6500         0x70
#define MS_WHO_MPU6050         0x68

#define MS_PWR_RESET           0x80
#define MS_PWR_RUN             0x01   /* SLEEP 0, CYCLE 0, CLKSEL 1 (PLL) */
#define MS_PWR_MASK            0x47   /* SLEEP + CLKSEL */
#define MS_CONFIG_VALUE        0x04
#define MS_CONFIG_MASK         0x07   /* DLPF_CFG */
#define MS_ACCEL_VALUE         0x08   /* +-4 g */
#define MS_ACCEL_MASK          0xF8   /* self-test X/Y/Z + full scale */
#define MS_ACCEL2_VALUE        0x04
#define MS_ACCEL2_MASK         0x0F   /* ACCEL_FCHOICE_B + A_DLPF_CFG */
#define MS_LSB_PER_G           8192.0f

#define MS_RESET_WAIT_MS       100u   /* after the device reset (value used by the firmware since v0.3) */
#define MS_WAKE_WAIT_MS        50u    /* after leaving sleep */
#define MS_VERIFY_MS           1000u
#define MS_RETRY_MS            5000u
#define MS_MAX_FAILED_ATTEMPTS 10u
#define MS_MAX_READ_ERRORS     25u
#define MS_FROZEN_SAMPLES      50u

typedef enum { MS_MODEL_NONE = 0, MS_MODEL_MPU6500 = 1, MS_MODEL_MPU6050 = 2, MS_MODEL_UNSUPPORTED = 3 } ms_model;
static const char *const MS_MODEL_NAMES[4] = { "none", "mpu6500", "mpu6050", "unsupported" };

typedef enum {
    MS_ST_ABSENT = 0,      /* not found, unsupported, or failed its boot configuration: never used          */
    MS_ST_RESETTING,       /* device reset written, waiting MS_RESET_WAIT_MS                                 */
    MS_ST_WAKING,          /* run mode written, waiting MS_WAKE_WAIT_MS                                      */
    MS_ST_READY,           /* configured and verified: samples are delivered                                 */
    MS_ST_FAULT,           /* was ready; a check failed: no samples, recovery pending                        */
    MS_ST_LOST             /* recovery abandoned (identity changed or attempts exhausted) until reboot       */
} ms_state;
static const char *const MS_STATE_NAMES[6] = { "absent", "resetting", "waking", "ready", "fault", "lost" };

typedef enum {
    MS_FAULT_NONE = 0, MS_FAULT_BUS, MS_FAULT_IDENTITY, MS_FAULT_CONFIG, MS_FAULT_FROZEN, MS_FAULT_MODEL_CHANGED
} ms_fault;
static const char *const MS_FAULT_NAMES[6] = { "none", "bus", "identity", "config", "frozen", "model_changed" };

typedef struct {
    int (*read)(void *ctx, uint8_t reg, uint8_t *buf, uint8_t n);   /* returns n on success */
    int (*write)(void *ctx, uint8_t reg, uint8_t value);           /* returns 1 on success */
    void *ctx;
} ms_hal;

typedef struct {
    ms_hal hal;
    ms_model model;            /* identity at boot (fixed for the run)            */
    uint8_t who_am_i;          /* raw WHO_AM_I at boot (0 when the read failed)   */
    uint8_t configured_at_boot;
    ms_state state;
    ms_fault fault;            /* last fault                                      */
    uint32_t t_mark_ms, t_verify_ms;
    uint8_t last_raw[6], have_last;
    uint32_t same_count, consecutive_read_errors, failed_attempts;
    uint32_t read_errors, rejected_samples, faults, recoveries, samples;
} motion_sensor;

static inline ms_model ms_classify(uint8_t who) {
    if (who == MS_WHO_MPU6500) return MS_MODEL_MPU6500;
    if (who == MS_WHO_MPU6050) return MS_MODEL_MPU6050;
    if (who == 0x00 || who == 0xFF) return MS_MODEL_NONE;
    return MS_MODEL_UNSUPPORTED;
}
static inline int ms_supported(ms_model m) { return m == MS_MODEL_MPU6500 || m == MS_MODEL_MPU6050; }
static inline int ms_busy(const motion_sensor *s) { return s->state == MS_ST_RESETTING || s->state == MS_ST_WAKING; }
static inline int ms_ready(const motion_sensor *s) { return s->state == MS_ST_READY; }
/* Every counted error: failed reads, discarded samples and faults (reported as the device's imu_read_errors). */
static inline uint32_t ms_error_count(const motion_sensor *s) { return s->read_errors + s->rejected_samples + s->faults; }

static inline int ms__read1(motion_sensor *s, uint8_t reg, uint8_t *v) { return s->hal.read(s->hal.ctx, reg, v, 1) == 1; }

static inline void ms__fault(motion_sensor *s, ms_fault f, uint32_t now_ms) {
    s->fault = f; s->faults++; s->t_mark_ms = now_ms; s->have_last = 0; s->same_count = 0;
    s->consecutive_read_errors = 0;
    if (!s->configured_at_boot) s->state = MS_ST_ABSENT;            /* boot configuration failed: never used */
    else if (f == MS_FAULT_MODEL_CHANGED) s->state = MS_ST_LOST;
    else s->state = MS_ST_FAULT;
}

/* Identity and every configured register, read back. Returns MS_FAULT_NONE when everything matches. */
static inline ms_fault ms__verify(motion_sensor *s) {
    uint8_t v = 0;
    if (!ms__read1(s, MS_REG_WHO_AM_I, &v)) return MS_FAULT_BUS;
    if (ms_classify(v) != s->model) return ms_supported(ms_classify(v)) ? MS_FAULT_MODEL_CHANGED : MS_FAULT_IDENTITY;
    if (!ms__read1(s, MS_REG_PWR_MGMT_1, &v)) return MS_FAULT_BUS;
    if ((v & MS_PWR_MASK) != MS_PWR_RUN) return MS_FAULT_CONFIG;
    if (!ms__read1(s, MS_REG_CONFIG, &v)) return MS_FAULT_BUS;
    if ((v & MS_CONFIG_MASK) != MS_CONFIG_VALUE) return MS_FAULT_CONFIG;
    if (!ms__read1(s, MS_REG_ACCEL_CONFIG, &v)) return MS_FAULT_BUS;
    if ((v & MS_ACCEL_MASK) != MS_ACCEL_VALUE) return MS_FAULT_CONFIG;
    if (s->model == MS_MODEL_MPU6500) {
        if (!ms__read1(s, MS_REG_ACCEL_CONFIG2, &v)) return MS_FAULT_BUS;
        if ((v & MS_ACCEL2_MASK) != MS_ACCEL2_VALUE) return MS_FAULT_CONFIG;
    }
    return MS_FAULT_NONE;
}

static inline int ms__start_reset(motion_sensor *s, uint32_t now_ms) {
    if (s->hal.write(s->hal.ctx, MS_REG_PWR_MGMT_1, MS_PWR_RESET) != 1) return 0;
    s->state = MS_ST_RESETTING; s->t_mark_ms = now_ms;
    return 1;
}

/* Identify the device and start its configuration. Returns 1 when a supported device was found and its reset was
   accepted (configuration continues in ms_step()); 0 otherwise (state ABSENT; s->model says why). */
static inline int ms_begin(motion_sensor *s, const ms_hal *hal, uint32_t now_ms) {
    memset(s, 0, sizeof *s);
    s->hal = *hal; s->state = MS_ST_ABSENT;
    uint8_t who = 0;
    if (!ms__read1(s, MS_REG_WHO_AM_I, &who)) { s->model = MS_MODEL_NONE; return 0; }
    s->who_am_i = who; s->model = ms_classify(who);
    if (!ms_supported(s->model)) return 0;
    if (!ms__start_reset(s, now_ms)) { ms__fault(s, MS_FAULT_BUS, now_ms); return 0; }
    return 1;
}

/* Advance the configuration / verification / recovery state machine. Non-blocking: call every loop pass. */
static inline void ms_step(motion_sensor *s, uint32_t now_ms) {
    switch (s->state) {
    case MS_ST_RESETTING:
        if ((uint32_t)(now_ms - s->t_mark_ms) < MS_RESET_WAIT_MS) return;
        {
            uint8_t who = 0;
            if (!ms__read1(s, MS_REG_WHO_AM_I, &who)) { ms__fault(s, MS_FAULT_BUS, now_ms); return; }
            ms_model m = ms_classify(who);
            if (m != s->model) { ms__fault(s, ms_supported(m) ? MS_FAULT_MODEL_CHANGED : MS_FAULT_IDENTITY, now_ms); return; }
        }
        if (s->hal.write(s->hal.ctx, MS_REG_PWR_MGMT_1, MS_PWR_RUN) != 1) { ms__fault(s, MS_FAULT_BUS, now_ms); return; }
        s->state = MS_ST_WAKING; s->t_mark_ms = now_ms;
        return;
    case MS_ST_WAKING: {
        if ((uint32_t)(now_ms - s->t_mark_ms) < MS_WAKE_WAIT_MS) return;
        int ok = s->hal.write(s->hal.ctx, MS_REG_CONFIG, MS_CONFIG_VALUE) == 1
              && s->hal.write(s->hal.ctx, MS_REG_ACCEL_CONFIG, MS_ACCEL_VALUE) == 1
              && (s->model != MS_MODEL_MPU6500 || s->hal.write(s->hal.ctx, MS_REG_ACCEL_CONFIG2, MS_ACCEL2_VALUE) == 1);
        ms_fault f = ok ? ms__verify(s) : MS_FAULT_BUS;
        if (f != MS_FAULT_NONE) { ms__fault(s, f, now_ms); return; }
        if (s->configured_at_boot) s->recoveries++;
        s->configured_at_boot = 1; s->state = MS_ST_READY; s->fault = MS_FAULT_NONE;
        s->t_verify_ms = now_ms; s->failed_attempts = 0; s->have_last = 0; s->same_count = 0;
        s->consecutive_read_errors = 0;
        return;
    }
    case MS_ST_READY:
        if ((uint32_t)(now_ms - s->t_verify_ms) >= MS_VERIFY_MS) {
            s->t_verify_ms = now_ms;
            ms_fault f = ms__verify(s);
            if (f != MS_FAULT_NONE) ms__fault(s, f, now_ms);
        }
        return;
    case MS_ST_FAULT: {
        if ((uint32_t)(now_ms - s->t_mark_ms) < MS_RETRY_MS) return;
        if (s->failed_attempts >= MS_MAX_FAILED_ATTEMPTS) { s->state = MS_ST_LOST; return; }
        s->failed_attempts++;
        s->t_mark_ms = now_ms;
        uint8_t who = 0;
        if (!ms__read1(s, MS_REG_WHO_AM_I, &who)) return;                       /* stay in FAULT, retry later */
        ms_model m = ms_classify(who);
        if (m != s->model) {
            if (ms_supported(m)) { s->fault = MS_FAULT_MODEL_CHANGED; s->faults++; s->state = MS_ST_LOST; }
            return;                                                             /* none / unsupported: retry later */
        }
        (void)ms__start_reset(s, now_ms);                                       /* failure: stays FAULT */
        return;
    }
    default:
        return;
    }
}

/* Read one sample. Returns 1 and the acceleration magnitude in g when the sensor is READY and the sample passed
   every check; 0 otherwise (nothing to deliver). */
static inline int ms_sample(motion_sensor *s, uint32_t now_ms, float *magnitude_g) {
    if (s->state != MS_ST_READY) return 0;
    uint8_t b[6];
    if (s->hal.read(s->hal.ctx, MS_REG_ACCEL_XOUT_H, b, 6) != 6) {
        s->read_errors++;
        if (++s->consecutive_read_errors >= MS_MAX_READ_ERRORS) ms__fault(s, MS_FAULT_BUS, now_ms);
        return 0;
    }
    uint8_t cfg = 0;
    if (!ms__read1(s, MS_REG_ACCEL_CONFIG, &cfg)) {
        s->read_errors++; s->rejected_samples++;
        if (++s->consecutive_read_errors >= MS_MAX_READ_ERRORS) ms__fault(s, MS_FAULT_BUS, now_ms);
        return 0;
    }
    s->consecutive_read_errors = 0;
    if ((cfg & MS_ACCEL_MASK) != MS_ACCEL_VALUE) { s->rejected_samples++; ms__fault(s, MS_FAULT_CONFIG, now_ms); return 0; }
    if (s->have_last && memcmp(b, s->last_raw, 6) == 0) {
        if (++s->same_count >= MS_FROZEN_SAMPLES - 1u) { s->rejected_samples++; ms__fault(s, MS_FAULT_FROZEN, now_ms); return 0; }
    } else {
        s->same_count = 0;
    }
    memcpy(s->last_raw, b, 6); s->have_last = 1;
    float x = (float)(int16_t)((uint16_t)b[0] << 8 | b[1]) / MS_LSB_PER_G;
    float y = (float)(int16_t)((uint16_t)b[2] << 8 | b[3]) / MS_LSB_PER_G;
    float z = (float)(int16_t)((uint16_t)b[4] << 8 | b[5]) / MS_LSB_PER_G;
    *magnitude_g = sqrtf(x * x + y * y + z * z);
    s->samples++;
    return 1;
}

#endif  // AURALIS_MOTION_SENSOR_H
