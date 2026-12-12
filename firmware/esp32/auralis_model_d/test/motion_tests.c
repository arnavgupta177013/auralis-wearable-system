/*
 * motion_tests.c - deterministic host tests of motion_sensor.h (MPU6500 / MPU6050 driver) against a simulated
 * register-level device:
 *   identity     WHO_AM_I classification; supported devices configure, every other identity is refused untouched
 *   configure    device-specific initialisation and read-back (MPU6500 ACCEL_CONFIG2 only), non-blocking waits,
 *                scale (+-4 g, 8192 LSB/g), millisecond counter wrap
 *   faults       fault injection: NACK, ignored writes, spontaneous device reset (MPU6500 back to +-2 g, MPU6050 back to
 *                SLEEP), frozen output, isolated and persistent read errors, identity change, bounded recovery
 *   pipeline     only validated samples reach the inference pipeline's motion statistics
 *
 *   usage: motion_tests <group>|all     output: "PASS <name>" / "FAIL <name>: <detail>" / "INFO <text>"
 *
 * The simulated device follows the register maps (MPU-6500 rev 2.1: reset values 0x00 except PWR_MGMT_1 0x01 and
 * WHO_AM_I 0x70; MPU-6000/6050 rev 4.0: PWR_MGMT_1 0x40 = SLEEP after reset, WHO_AM_I 0x68, no ACCEL_CONFIG2). It is a
 * MODEL: nothing here is evidence about the module fitted to the perfboard.
 */
#ifdef _MSC_VER
#pragma warning(disable: 4127)
#endif
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <math.h>
#include "../motion_sensor.h"
#include "../inference_pipeline.h"

static int g_fail = 0, g_pass = 0;
#define CHECK(name, cond, ...) do { if (cond) { g_pass++; printf("PASS %s\n", name); } \
    else { g_fail++; printf("FAIL %s: ", name); printf(__VA_ARGS__); printf("\n"); } } while (0)

/* ================================================================== simulated device */
typedef struct {
    uint8_t who;                 /* identity reported                                    */
    int is6500;                  /* register behaviour: 1 MPU6500, 0 MPU6050              */
    uint8_t reg[128];
    int nack;                    /* every transaction fails                               */
    int fail_reads;              /* the next n data reads fail                            */
    int ignore_write_reg;        /* writes to this register are acknowledged but ignored  */
    int nack_write_reg;          /* writes to this register are not acknowledged          */
    int freeze;                  /* data registers stop updating                          */
    double gx, gy, gz;           /* true acceleration (g)                                 */
    uint32_t noise;              /* LCG state                                             */
    long reads, writes, ops, writes_to[128];
    int16_t last[3];
} sim_dev;

static void sim_power_on(sim_dev *d, uint8_t who, int is6500) {
    memset(d, 0, sizeof *d);
    d->who = who; d->is6500 = is6500; d->ignore_write_reg = -1; d->nack_write_reg = -1;
    d->reg[MS_REG_PWR_MGMT_1] = is6500 ? 0x01 : 0x40;
    d->gz = 1.0; d->noise = 12345u;
}
static void sim_device_reset(sim_dev *d) {          /* register reset, as after a supply glitch or PWR_MGMT_1 bit 7 */
    memset(d->reg, 0, sizeof d->reg);
    d->reg[MS_REG_PWR_MGMT_1] = d->is6500 ? 0x01 : 0x40;
}
static int sim_noise(sim_dev *d) { d->noise = d->noise * 1103515245u + 12345u; return (int)((d->noise >> 16) % 31u) - 15; }
static void sim_update(sim_dev *d) {
    int sleeping = d->reg[MS_REG_PWR_MGMT_1] & 0x40;
    if (sleeping || d->freeze) return;                /* data registers hold their last value */
    double lsb = ((d->reg[MS_REG_ACCEL_CONFIG] >> 3) & 3) == 1 ? 8192.0 : (((d->reg[MS_REG_ACCEL_CONFIG] >> 3) & 3) == 0 ? 16384.0 : 4096.0);
    double g[3] = { d->gx, d->gy, d->gz };
    for (int k = 0; k < 3; k++) {
        double v = g[k] * lsb + sim_noise(d);
        if (v > 32767) v = 32767;
        if (v < -32768) v = -32768;
        d->last[k] = (int16_t)v;
        d->reg[MS_REG_ACCEL_XOUT_H + 2 * k] = (uint8_t)((uint16_t)d->last[k] >> 8);
        d->reg[MS_REG_ACCEL_XOUT_H + 2 * k + 1] = (uint8_t)((uint16_t)d->last[k] & 0xFF);
    }
}
static int sim_read(void *ctx, uint8_t reg, uint8_t *b, uint8_t n) {
    sim_dev *d = (sim_dev *)ctx; d->ops++; d->reads++;
    if (d->nack) return 0;
    if (reg == MS_REG_ACCEL_XOUT_H && d->fail_reads > 0) { d->fail_reads--; return 0; }
    if (reg == MS_REG_ACCEL_XOUT_H) sim_update(d);
    for (uint8_t k = 0; k < n; k++) {
        uint8_t r = (uint8_t)(reg + k);
        b[k] = r == MS_REG_WHO_AM_I ? d->who : (!d->is6500 && r == MS_REG_ACCEL_CONFIG2) ? 0x00 : d->reg[r & 127];
    }
    return n;
}
static int sim_write(void *ctx, uint8_t reg, uint8_t v) {
    sim_dev *d = (sim_dev *)ctx; d->ops++; d->writes++; d->writes_to[reg & 127]++;
    if (d->nack || reg == d->nack_write_reg) return 0;
    if (reg == d->ignore_write_reg) return 1;
    if (reg == MS_REG_PWR_MGMT_1 && (v & 0x80)) { sim_device_reset(d); return 1; }
    if (!d->is6500 && reg == MS_REG_ACCEL_CONFIG2) return 1;   /* not implemented on the MPU6050 */
    d->reg[reg & 127] = v;
    return 1;
}

static sim_dev D;
static const ms_hal HAL = { sim_read, sim_write, &D };
static motion_sensor M;

/* run the state machine in 1 ms steps until not busy (bounded); returns the time reached */
static uint32_t settle(uint32_t t, uint32_t max_ms) {
    for (uint32_t k = 0; k < max_ms && ms_busy(&M); k++) { t++; ms_step(&M, t); }
    return t;
}
static int boot(uint8_t who, int is6500, uint32_t t0) {
    sim_power_on(&D, who, is6500);
    if (!ms_begin(&M, &HAL, t0)) return 0;
    settle(t0, 1000);
    return ms_ready(&M);
}

/* ================================================================== identity */
static void test_identity(void) {
    CHECK("who_0x70_is_mpu6500", ms_classify(0x70) == MS_MODEL_MPU6500, "%d", ms_classify(0x70));
    CHECK("who_0x68_is_mpu6050", ms_classify(0x68) == MS_MODEL_MPU6050, "%d", ms_classify(0x68));
    CHECK("who_0x00_and_0xff_are_no_device", ms_classify(0x00) == MS_MODEL_NONE && ms_classify(0xFF) == MS_MODEL_NONE, "x");
    {   static const uint8_t other[] = { 0x71, 0x73, 0x74, 0x98, 0x12, 0x69, 0x6A, 0x19, 0x0C, 0x7D };
        int ok = 1;
        for (unsigned k = 0; k < sizeof other; k++) if (ms_classify(other[k]) != MS_MODEL_UNSUPPORTED) ok = 0;
        int all = 1;   /* every byte: exactly two identities are supported */
        for (int w = 0; w < 256; w++) if (ms_supported(ms_classify((uint8_t)w)) != (w == 0x70 || w == 0x68)) all = 0;
        CHECK("other_identities_are_unsupported", ok && all, "x"); }
    CHECK("model_names", !strcmp(MS_MODEL_NAMES[MS_MODEL_MPU6500], "mpu6500") && !strcmp(MS_MODEL_NAMES[MS_MODEL_MPU6050], "mpu6050") &&
          !strcmp(MS_MODEL_NAMES[MS_MODEL_UNSUPPORTED], "unsupported"), "x");

    /* unsupported identity: refused without a single write; never sampled; never recovered */
    {   static const uint8_t other[] = { 0x71, 0x73, 0x98, 0x12 };
        int ok = 1;
        for (unsigned k = 0; k < sizeof other; k++) {
            sim_power_on(&D, other[k], 1);
            int r = ms_begin(&M, &HAL, 0);
            float g = 0; int s = ms_sample(&M, 1, &g);
            for (uint32_t t = 0; t < 60000; t += 10) ms_step(&M, t);
            if (r || M.state != MS_ST_ABSENT || M.model != MS_MODEL_UNSUPPORTED || M.who_am_i != other[k] || D.writes != 0 || s) ok = 0;
        }
        CHECK("unsupported_identity_refused_without_any_write", ok, "state %d writes %ld", M.state, D.writes); }
    sim_power_on(&D, 0x70, 1); D.nack = 1;
    CHECK("no_acknowledge_is_absent", !ms_begin(&M, &HAL, 0) && M.state == MS_ST_ABSENT && M.model == MS_MODEL_NONE && D.writes == 0, "x");
    sim_power_on(&D, 0xFF, 1);
    CHECK("bus_reading_0xff_is_absent_untouched", !ms_begin(&M, &HAL, 0) && M.model == MS_MODEL_NONE && D.writes == 0, "x");
    sim_power_on(&D, 0x00, 1);
    CHECK("bus_reading_0x00_is_absent_untouched", !ms_begin(&M, &HAL, 0) && M.model == MS_MODEL_NONE && D.writes == 0, "x");
}

/* ================================================================== configure */
static void test_configure(void) {
    /* MPU6500 */
    sim_power_on(&D, 0x70, 1);
    CHECK("mpu6500_begin_starts_reset", ms_begin(&M, &HAL, 1000) && M.state == MS_ST_RESETTING && M.model == MS_MODEL_MPU6500, "state %d", M.state);
    long w0 = D.writes; ms_step(&M, 1000 + MS_RESET_WAIT_MS - 1);
    CHECK("reset_wait_is_respected", M.state == MS_ST_RESETTING && D.writes == w0, "state %d", M.state);
    float g = 0;
    CHECK("no_sample_while_configuring", !ms_sample(&M, 1050, &g), "x");
    ms_step(&M, 1000 + MS_RESET_WAIT_MS);
    CHECK("wake_written_after_reset_wait", M.state == MS_ST_WAKING && D.reg[MS_REG_PWR_MGMT_1] == MS_PWR_RUN, "state %d pwr 0x%02x", M.state, D.reg[MS_REG_PWR_MGMT_1]);
    ms_step(&M, 1000 + MS_RESET_WAIT_MS + MS_WAKE_WAIT_MS - 1);
    CHECK("wake_wait_is_respected", M.state == MS_ST_WAKING, "state %d", M.state);
    ms_step(&M, 1000 + MS_RESET_WAIT_MS + MS_WAKE_WAIT_MS);
    CHECK("mpu6500_ready_after_verified_configuration", ms_ready(&M) && M.configured_at_boot, "state %d fault %d", M.state, M.fault);
    CHECK("mpu6500_registers", D.reg[MS_REG_CONFIG] == 0x04 && D.reg[MS_REG_ACCEL_CONFIG] == 0x08 && D.reg[MS_REG_ACCEL_CONFIG2] == 0x04 &&
          D.reg[MS_REG_PWR_MGMT_1] == 0x01, "cfg 0x%02x acc 0x%02x acc2 0x%02x", D.reg[MS_REG_CONFIG], D.reg[MS_REG_ACCEL_CONFIG], D.reg[MS_REG_ACCEL_CONFIG2]);
    D.gx = 0; D.gy = 0; D.gz = 1.0;
    int s = ms_sample(&M, 1200, &g);
    CHECK("mpu6500_one_g_reads_one_g", s && fabsf(g - 1.0f) < 0.003f, "s %d g %.5f", s, g);
    D.gx = 1.0; D.gy = -1.0; D.gz = 2.0;
    s = ms_sample(&M, 1220, &g);
    CHECK("scale_is_8192_lsb_per_g", s && fabsf(g - (float)sqrt(6.0)) < 0.005f, "g %.5f", g);

    /* MPU6050: wakes from SLEEP, no ACCEL_CONFIG2 write */
    int ok = boot(0x68, 0, 5000);
    CHECK("mpu6050_configured_from_sleep", ok && M.model == MS_MODEL_MPU6050 && D.reg[MS_REG_PWR_MGMT_1] == 0x01, "state %d fault %d pwr 0x%02x", M.state, M.fault, D.reg[MS_REG_PWR_MGMT_1]);
    CHECK("mpu6050_accel_config2_never_written", D.writes_to[MS_REG_ACCEL_CONFIG2] == 0, "%ld", D.writes_to[MS_REG_ACCEL_CONFIG2]);
    CHECK("mpu6050_registers", D.reg[MS_REG_CONFIG] == 0x04 && D.reg[MS_REG_ACCEL_CONFIG] == 0x08, "x");
    D.gx = 0; D.gy = 0; D.gz = 1.0;
    s = ms_sample(&M, 6000, &g);
    CHECK("mpu6050_one_g_reads_one_g", s && fabsf(g - 1.0f) < 0.003f, "s %d g %.5f", s, g);

    /* both sensors deliver the same magnitude for the same acceleration */
    {   float a = 0, b = 0; boot(0x70, 1, 0); D.gx = 0.3; D.gy = 0.2; D.gz = 0.9; D.noise = 7; ms_sample(&M, 400, &a);
        boot(0x68, 0, 0); D.gx = 0.3; D.gy = 0.2; D.gz = 0.9; D.noise = 7; ms_sample(&M, 400, &b);
        CHECK("same_magnitude_on_both_devices", a == b && a > 0.9f, "%.6f %.6f", a, b); }

    /* non-blocking: no ms_step call does more than a bounded number of bus transactions */
    {   sim_power_on(&D, 0x70, 1); ms_begin(&M, &HAL, 0); long worst = 0;
        for (uint32_t t = 1; t < 5000; t++) { long o = D.ops; ms_step(&M, t); if (D.ops - o > worst) worst = D.ops - o; }
        CHECK("each_step_is_bounded", worst <= 8, "worst %ld transactions", worst); }

    /* millisecond counter wrap */
    {   sim_power_on(&D, 0x70, 1); uint32_t t0 = 0xFFFFFFF0u;
        ms_begin(&M, &HAL, t0); uint32_t t = settle(t0, 1000);
        CHECK("millis_wrap_handled", ms_ready(&M) && t == t0 + MS_RESET_WAIT_MS + MS_WAKE_WAIT_MS, "state %d t %u", M.state, (unsigned)t); }

    /* configuration fails at boot: never used, never retried */
    sim_power_on(&D, 0x70, 1); D.ignore_write_reg = MS_REG_ACCEL_CONFIG;
    ms_begin(&M, &HAL, 0); settle(0, 1000);
    {   long w = D.writes; float gg; int any = 0;
        for (uint32_t t = 200; t < 120000; t += 20) { ms_step(&M, t); any |= ms_sample(&M, t, &gg); }
        CHECK("ignored_write_at_boot_is_absent_and_never_retried", M.state == MS_ST_ABSENT && M.fault == MS_FAULT_CONFIG && !M.configured_at_boot &&
              D.writes == w && !any, "state %d fault %d writes %ld/%ld", M.state, M.fault, D.writes, w); }
    sim_power_on(&D, 0x70, 1); D.ignore_write_reg = MS_REG_ACCEL_CONFIG2;
    ms_begin(&M, &HAL, 0); settle(0, 1000);
    CHECK("mpu6500_accel_config2_is_verified", M.state == MS_ST_ABSENT && M.fault == MS_FAULT_CONFIG, "state %d fault %d", M.state, M.fault);
    sim_power_on(&D, 0x68, 0); D.ignore_write_reg = MS_REG_PWR_MGMT_1;   /* stays in SLEEP (reset also ignored) */
    ms_begin(&M, &HAL, 0); settle(0, 1000);
    CHECK("mpu6050_left_in_sleep_is_refused", M.state == MS_ST_ABSENT && M.fault == MS_FAULT_CONFIG, "state %d fault %d", M.state, M.fault);
    sim_power_on(&D, 0x70, 1); D.nack_write_reg = MS_REG_CONFIG;
    ms_begin(&M, &HAL, 0); settle(0, 1000);
    CHECK("nack_on_configuration_write_is_absent", M.state == MS_ST_ABSENT && M.fault == MS_FAULT_BUS, "state %d fault %d", M.state, M.fault);
    sim_power_on(&D, 0x70, 1); D.nack_write_reg = MS_REG_PWR_MGMT_1;
    CHECK("nack_on_reset_is_absent", !ms_begin(&M, &HAL, 0) && M.state == MS_ST_ABSENT, "state %d", M.state);
    sim_power_on(&D, 0x70, 1); ms_begin(&M, &HAL, 0); D.who = 0x68;      /* other device answers after the reset */
    settle(0, 1000);
    CHECK("identity_change_during_boot_is_absent", M.state == MS_ST_ABSENT && M.fault == MS_FAULT_MODEL_CHANGED, "state %d fault %d", M.state, M.fault);
    sim_power_on(&D, 0x70, 1); ms_begin(&M, &HAL, 0); D.who = 0x71;
    settle(0, 1000);
    CHECK("unsupported_identity_after_reset_is_absent", M.state == MS_ST_ABSENT && M.fault == MS_FAULT_IDENTITY, "state %d fault %d", M.state, M.fault);
}

/* ================================================================== faults */
static uint32_t run_samples(uint32_t t, int n, int *delivered, float *max_g) {
    float g;
    for (int k = 0; k < n; k++) {
        t += 20; ms_step(&M, t);
        if (ms_sample(&M, t, &g)) { (*delivered)++; if (g > *max_g) *max_g = g; }
    }
    return t;
}

static void test_faults(void) {
    int del; float mx;
    /* MPU6500 spontaneous reset: comes back AWAKE at +-2 g (every magnitude doubled): no doubled sample is delivered */
    boot(0x70, 1, 0); del = 0; mx = 0;
    uint32_t t = run_samples(200, 100, &del, &mx);
    CHECK("healthy_mpu6500_delivers_every_sample", del == 100 && M.faults == 0 && mx < 1.01f, "del %d faults %u max %.4f", del, (unsigned)M.faults, mx);
    sim_device_reset(&D); del = 0; mx = 0;
    float g; int s = ms_sample(&M, t + 20, &g);
    CHECK("mpu6500_reset_sample_rejected", !s && M.state == MS_ST_FAULT && M.fault == MS_FAULT_CONFIG && M.rejected_samples == 1, "s %d state %d fault %d", s, M.state, M.fault);
    t = run_samples(t + 20, 200, &del, &mx);     /* 4 s: still in the retry delay */
    CHECK("no_sample_while_faulted", del == 0, "del %d", del);
    t = run_samples(t, 300, &del, &mx);          /* recovery after MS_RETRY_MS, samples resume */
    CHECK("mpu6500_recovers_without_reboot", ms_ready(&M) && M.recoveries == 1 && del > 0 && mx < 1.01f, "state %d rec %u del %d max %.4f",
          M.state, (unsigned)M.recoveries, del, mx);
    CHECK("recovery_restored_configuration", D.reg[MS_REG_ACCEL_CONFIG] == 0x08 && D.reg[MS_REG_ACCEL_CONFIG2] == 0x04, "x");

    /* MPU6050 spontaneous reset: SLEEP, constant data that would look like stillness */
    boot(0x68, 0, 0); del = 0; mx = 0; t = run_samples(200, 50, &del, &mx);
    sim_device_reset(&D);
    s = ms_sample(&M, t + 20, &g);
    CHECK("mpu6050_reset_into_sleep_rejected", !s && M.state == MS_ST_FAULT && M.fault == MS_FAULT_CONFIG, "state %d fault %d", M.state, M.fault);
    del = 0; t = run_samples(t + 20, 400, &del, &mx);
    CHECK("mpu6050_recovers_from_sleep", ms_ready(&M) && M.recoveries == 1 && D.reg[MS_REG_PWR_MGMT_1] == 0x01, "state %d", M.state);

    /* SLEEP set with the range intact (e.g. a corrupted PWR_MGMT_1): the periodic verification finds it within 1 s */
    boot(0x68, 0, 0); del = 0; t = run_samples(200, 10, &del, &mx);
    D.reg[MS_REG_PWR_MGMT_1] = 0x41;
    uint32_t t_bad = t; del = 0;
    while (ms_ready(&M) && t < t_bad + 5000) { t += 20; ms_step(&M, t); if (ms_sample(&M, t, &g)) del++; }
    CHECK("sleep_found_by_periodic_verification", M.state == MS_ST_FAULT && M.fault == MS_FAULT_CONFIG &&
          t - t_bad <= MS_VERIFY_MS + 20 && del < (int)MS_FROZEN_SAMPLES, "state %d fault %d after %u ms, %d frozen samples delivered",
          M.state, M.fault, (unsigned)(t - t_bad), del);
    printf("INFO sleep detected after %u ms (%s), %d frozen samples delivered first\n", (unsigned)(t - t_bad), MS_FAULT_NAMES[M.fault], del);

    /* frozen output with the configuration intact */
    boot(0x70, 1, 0); del = 0; t = run_samples(200, 10, &del, &mx);
    D.freeze = 1; ms_sample(&M, t, &g);  /* latch the frozen value */
    del = 0; t_bad = t;
    {   uint32_t verify_mark = M.t_verify_ms; (void)verify_mark;
        while (ms_ready(&M) && t < t_bad + 5000) { t += 20; ms_step(&M, t); if (ms_sample(&M, t, &g)) del++; } }
    CHECK("frozen_output_faults", M.state == MS_ST_FAULT && M.fault == MS_FAULT_FROZEN && del <= (int)MS_FROZEN_SAMPLES - 1,
          "state %d fault %d delivered %d", M.state, M.fault, del);
    printf("INFO frozen output: fault after %d further identical samples delivered (limit %u)\n", del, (unsigned)MS_FROZEN_SAMPLES - 1u);

    /* isolated read errors: dropped and counted, no fault; persistent errors: fault */
    boot(0x70, 1, 0); del = 0; t = 200;
    D.fail_reads = 3; t = run_samples(t, 10, &del, &mx);
    CHECK("isolated_read_errors_drop_samples_only", ms_ready(&M) && del == 7 && M.read_errors == 3 && ms_error_count(&M) == 3, "state %d del %d err %u",
          M.state, del, (unsigned)M.read_errors);
    D.fail_reads = (int)MS_MAX_READ_ERRORS; del = 0; t = run_samples(t, (int)MS_MAX_READ_ERRORS, &del, &mx);
    CHECK("persistent_read_errors_fault", M.state == MS_ST_FAULT && M.fault == MS_FAULT_BUS && del == 0, "state %d fault %d", M.state, M.fault);
    del = 0; t = run_samples(t, 400, &del, &mx);
    CHECK("bus_fault_recovers", ms_ready(&M) && del > 0, "state %d", M.state);

    /* read errors spread out (every other sample, three times the escalation limit in total): never a fault */
    boot(0x70, 1, 0); del = 0; t = 200;
    for (int k = 0; k < 3 * (int)MS_MAX_READ_ERRORS; k++) { D.fail_reads = 1; t = run_samples(t, 2, &del, &mx); }
    CHECK("spaced_read_errors_never_fault", ms_ready(&M) && M.faults == 0 && M.read_errors == 3u * MS_MAX_READ_ERRORS &&
          del == 3 * (int)MS_MAX_READ_ERRORS, "state %d faults %u errors %u del %d", M.state, (unsigned)M.faults, (unsigned)M.read_errors, del);

    /* identity changes while the configuration registers still read back correctly: the periodic verification
       re-reads WHO_AM_I, so a different supported model is lost and an unsupported identity is an identity fault */
    boot(0x70, 1, 0); t = run_samples(200, 5, &del, &mx); D.who = 0x68; t_bad = t; del = 0;
    while (M.state == MS_ST_READY && t < t_bad + 5000) { t += 20; ms_step(&M, t); if (ms_sample(&M, t, &g)) del++; }
    CHECK("identity_change_found_by_periodic_verification", M.state == MS_ST_LOST && M.fault == MS_FAULT_MODEL_CHANGED &&
          t - t_bad <= MS_VERIFY_MS + 20, "state %d fault %d after %u ms", M.state, M.fault, (unsigned)(t - t_bad));
    boot(0x70, 1, 0); t = run_samples(200, 5, &del, &mx); D.who = 0x71; t_bad = t;
    while (M.state == MS_ST_READY && t < t_bad + 5000) { t += 20; ms_step(&M, t); ms_sample(&M, t, &g); }
    CHECK("unsupported_identity_found_by_periodic_verification", M.state == MS_ST_FAULT && M.fault == MS_FAULT_IDENTITY &&
          t - t_bad <= MS_VERIFY_MS + 20, "state %d fault %d after %u ms", M.state, M.fault, (unsigned)(t - t_bad));

    /* device replaced by another supported model: lost until reboot (no silent change of identity) */
    boot(0x70, 1, 0); t = 200; sim_device_reset(&D); D.who = 0x68; D.is6500 = 0; D.reg[MS_REG_PWR_MGMT_1] = 0x40;
    ms_sample(&M, t, &g);
    del = 0; t = run_samples(t, 3000, &del, &mx);   /* 60 s */
    CHECK("model_change_is_lost_until_reboot", M.state == MS_ST_LOST && M.fault == MS_FAULT_MODEL_CHANGED && del == 0, "state %d fault %d del %d",
          M.state, M.fault, del);

    /* device gone for good: retries every MS_RETRY_MS, abandoned after MS_MAX_FAILED_ATTEMPTS */
    boot(0x70, 1, 0); t = 200; D.nack = 1;
    del = 0; t = run_samples(t, (int)MS_MAX_READ_ERRORS, &del, &mx);
    CHECK("disconnect_faults", M.state == MS_ST_FAULT, "state %d", M.state);
    {   long r0 = D.reads; uint32_t t0 = t;
        t = run_samples(t, 5000, &del, &mx);        /* 100 s */
        long attempts = D.reads - r0;               /* every attempt is exactly one WHO_AM_I read (NACKed) */
        CHECK("recovery_is_rate_limited_and_bounded", M.state == MS_ST_LOST && attempts == (long)MS_MAX_FAILED_ATTEMPTS && del == 0 &&
              (t - t0) >= MS_MAX_FAILED_ATTEMPTS * MS_RETRY_MS, "state %d attempts %ld", M.state, attempts);
        long r1 = D.reads; D.nack = 0; t = run_samples(t, 3000, &del, &mx);
        CHECK("lost_sensor_is_not_touched_again", D.reads == r1 && D.writes_to[MS_REG_PWR_MGMT_1] == 2 && del == 0, "reads %ld", D.reads - r1); }

    /* unsupported identity during recovery: not configured, retried, then abandoned */
    boot(0x70, 1, 0); t = 200; sim_device_reset(&D); D.who = 0x71;
    ms_sample(&M, t, &g); long wr = D.writes;
    del = 0; t = run_samples(t, 5000, &del, &mx);
    CHECK("unsupported_identity_in_recovery_never_configured", M.state == MS_ST_LOST && D.writes == wr && del == 0, "state %d writes %ld",
          M.state, D.writes - wr);

    /* error counter covers reads, rejected samples and faults (device imu_read_errors) */
    CHECK("error_count_is_the_sum", ms_error_count(&M) == M.read_errors + M.rejected_samples + M.faults, "x");
    CHECK("state_and_fault_names", !strcmp(MS_STATE_NAMES[MS_ST_LOST], "lost") && !strcmp(MS_FAULT_NAMES[MS_FAULT_FROZEN], "frozen"), "x");
}

/* ================================================================== pipeline */
static void test_pipeline(void) {
    /* 60 s at 50 Hz with a spontaneous MPU6500 reset at 20 s: every value reaching the pipeline is a validated +-4 g
       sample (the doubled +-2 g values never do), and the pipeline sums equal the delivered samples exactly. */
    static inference_pipeline ip; ip_config c; ip_default_config(&c); c.imu_present = 1; ip_init(&ip, &c);
    boot(0x70, 1, 0);
    double sum = 0; unsigned long n = 0; float mx = 0; uint32_t t = 200;
    for (int k = 0; k < 3000; k++) {
        t += 20; ms_step(&M, t);
        if (k == 1000) sim_device_reset(&D);
        float g;
        if (ms_sample(&M, t, &g)) { ip_push_motion(&ip, g); sum += g; n++; if (g > mx) mx = g; }
    }
    CHECK("pipeline_receives_exactly_the_validated_samples", ip.cur_n == n && fabs(ip.cur_sum - sum) < 1e-9 && n > 2000 && n < 3000,
          "ip n %lu delivered %lu", ip.cur_n, n);
    CHECK("no_doubled_magnitude_reaches_the_pipeline", mx < 1.01f, "max %.4f g", mx);

    /* a sensor that faults and stays lost: the pipeline's motion statistic becomes unknown (NaN), never "still" */
    ip_init(&ip, &c); boot(0x70, 1, 0); t = 200; D.nack = 0;
    for (int blk = 0; blk < IP_MOTION_BLOCKS + 2; blk++) {
        if (blk == 3) { D.nack = 1; }
        for (int k = 0; k < 250; k++) { float g; t += 20; ms_step(&M, t); if (ms_sample(&M, t, &g)) ip_push_motion(&ip, g); }
        ip__motion_close_block(&ip);
    }
    CHECK("lost_sensor_motion_is_unknown_not_still", isnan(ip__motion_sd(&ip)), "sd %f", (double)ip__motion_sd(&ip));
}

int main(int argc, char **argv) {
    const char *g = argc > 1 ? argv[1] : "all";
    int all = !strcmp(g, "all");
    if (all || !strcmp(g, "identity")) test_identity();
    if (all || !strcmp(g, "configure")) test_configure();
    if (all || !strcmp(g, "faults")) test_faults();
    if (all || !strcmp(g, "pipeline")) test_pipeline();
    printf("INFO motion_tests passed %d failed %d\n", g_pass, g_fail);
    return g_fail > 100 ? 100 : g_fail;
}
