/*
 * pipeline_replay.c - host replay of recorded signals through the embedded pipeline (inference_pipeline.h), for the
 * real-data parity tests (software/ml-models/wesad_edge_model/src/firmware_pipeline_parity.py). Plain C99.
 *
 *   pipeline_replay replay   BVP64.txt EDA4.txt CAL0 ACCMAG32.txt|-                  > windows.csv
 *       BVP at 64 Hz fed as grid samples (no acquisition layer); G1 on the last 30 s of the BVP samples themselves.
 *   pipeline_replay max30100 RAW.txt TRUE_RATE_HZ READ_MS JITTER_MS SEED EDA4.txt CAL0 ACCMAG32.txt|-  > windows.csv
 *       Emulated MAX30100 acquisition: RAW.txt holds integer IR codes sampled at TRUE_RATE_HZ (first sample at
 *       t = 1 ms); a 16-sample FIFO with overflow semantics is read every READ_MS +- JITTER_MS (deterministic LCG);
 *       bursts go through ppg_frontend.h (configured for 100 sps) to the 64 Hz grid and into the pipeline.
 *   pipeline_replay peaks    IN.txt                                                 > indices
 *       IN.txt: "n distance prominence" then n values; prints the kept peak indices of fe_find_peaks.
 *
 * Calibration is started manually when the EDA sample index equals CAL0 (as the WESAD streaming reference does),
 * for cal_duration_s (300 s). EDA samples are fed as valid (the ADS1115 frame checks do not apply to WESAD data);
 * EDA sample k is at host time (k + 1) * 250 ms. Outputs only per-window features and decisions: run on local data,
 * never published (the parity script writes aggregates only).
 */
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include "../inference_pipeline.h"

static inference_pipeline IP;
static ppg_frontend FE;
static float bvp_raw_ring[FE_N_BVP]; static unsigned bvp_raw_head; static unsigned long bvp_raw_n;

static void print_header(void) {
    printf("t_end_s,phase,inference,reasons,hr_mean,eda_slope_rel,scr_count_rel,logit,z_imputed,window_alert,"
           "smoothed_alert,alert_state,ppg_quality,n_beats,eda_range,eda_mean,motion_sd,flat_railed\n");
}
static void print_window(const auralis_inference_status *s, int flat_railed) {
    auralis_real xin[3] = { s->hr_mean_bpm, s->eda_slope_rel, s->scr_count_rel };
    printf("%.2f,%d,%d,%u,%.9g,%.9g,%.9g,%.9g,%.9g,%d,%d,%d,%.9g,%d,%.9g,%.9g,%.9g,%d\n",
           (double)s->window_end_us * 1e-6, (int)s->phase, (int)s->inference, (unsigned)s->reasons, s->hr_mean_bpm,
           s->eda_slope_rel, s->scr_count_rel, s->logit, (double)auralis_logit(xin), s->window_alert, s->smoothed_alert,
           (int)s->alert_state, s->ppg_quality, s->n_beats, s->eda_range_us, s->eda_mean_us, s->motion_sd_g, flat_railed);
}
static void print_summary(void) {
    fprintf(stderr, "cal_state %d cal_result %u sigma_lp_cal %.9g sigma_ph_cal %.9g cal_windows %d windows %lu valid %lu "
            "withheld %lu not_ready %lu alerts_raised %lu\n", (int)IP.cal_state, (unsigned)IP.cal_result,
            IP.fe.sigma_lp_cal, IP.fe.sigma_ph_cal, IP.cal_windows, IP.diag.windows_total, IP.diag.windows_valid,
            IP.diag.windows_withheld, IP.diag.windows_not_ready, IP.diag.alerts_raised);
}

static int read_acc8(FILE *fa, ip_config *c) {
    if (!fa) return 0;
    double a;
    for (int k = 0; k < 8; k++) { if (fscanf(fa, "%lf", &a) != 1) { c->imu_present = 0; return 0; } ip_push_motion(&IP, (float)a); }
    return 1;
}

static int cmd_replay(int argc, char **argv) {
    if (argc < 6) return 2;
    FILE *fb = fopen(argv[2], "r"), *fe = fopen(argv[3], "r");
    FILE *fa = strcmp(argv[5], "-") ? fopen(argv[5], "r") : NULL;
    if (!fb || !fe || (strcmp(argv[5], "-") && !fa)) { fprintf(stderr, "cannot open input\n"); return 2; }
    unsigned long cal0 = strtoul(argv[4], 0, 10);
    ip_config c; ip_default_config(&c); c.manual_calibration = 1; c.imu_present = fa != NULL;
    ip_init(&IP, &c);
    ip_ppg_status ps; memset(&ps, 0, sizeof ps);
    ps.clock_locked = 1; ps.rate_plausible = 1; ps.rate_hz = 64.0f;
    ps.last_contact_loss_us = ps.last_saturation_us = ps.last_discontinuity_us = INT64_MIN;
    print_header();
    double b, e; unsigned long je = 0, jb = 0; auralis_inference_status st;
    while (fscanf(fe, "%lf", &e) == 1) {
        for (int k = 0; k < 16; k++) {
            if (fscanf(fb, "%lf", &b) != 1) break;
            ppg_out_sample o; o.t_us = (int64_t)jb * PPG_FE_GRID_US; o.value = (float)b; o.flags = 0;
            ip_push_bvp(&IP, &o);
            bvp_raw_ring[bvp_raw_head] = (float)b; bvp_raw_head = (bvp_raw_head + 1) % FE_N_BVP; bvp_raw_n++; jb++;
        }
        read_acc8(fa, &IP.cfg);
        if (je == cal0) ip_begin_calibration(&IP);
        /* G1 on the last 30 s of raw BVP (time order does not matter for the rule) */
        ps.flat_railed = bvp_raw_n >= FE_N_BVP ? auralis_flat_railed(bvp_raw_ring, FE_N_BVP) : 1;
        eda_sample s; s.raw_us = s.conductance_us = (float)e; s.invalid = 0;
        if (ip_push_eda(&IP, &s, (int64_t)(je + 1) * 250000, &ps, &st)) print_window(&st, ps.flat_railed);
        je++;
    }
    print_summary();
    return 0;
}

static unsigned long lcg = 1;
static double lcg_u(void) { lcg = lcg * 1103515245UL + 12345UL; return (double)((lcg >> 8) & 0xFFFFFF) / 16777216.0; }

static int cmd_max30100(int argc, char **argv) {
    if (argc < 10) return 2;
    FILE *fr = fopen(argv[2], "r"), *fe = fopen(argv[7], "r");
    FILE *fa = strcmp(argv[9], "-") ? fopen(argv[9], "r") : NULL;
    if (!fr || !fe || (strcmp(argv[9], "-") && !fa)) { fprintf(stderr, "cannot open input\n"); return 2; }
    double true_rate = atof(argv[3]), read_ms = atof(argv[4]), jitter_ms = atof(argv[5]);
    lcg = strtoul(argv[6], 0, 10);
    unsigned long cal0 = strtoul(argv[8], 0, 10);
    ip_config c; ip_default_config(&c); c.manual_calibration = 1; c.imu_present = fa != NULL;
    ip_init(&IP, &c);
    ppg_fe_config pc; ppg_fe_default_config(&pc); ppg_fe_init(&FE, &pc);
    print_header();
    /* simulated sensor: sample k produced at 1000 us + k / true_rate; FIFO of 16, newest samples lost when full */
    uint32_t fifo[16]; int nf = 0, ovf = 0; unsigned long k_next = 0; int have_next = 0; unsigned rnext = 0;
    double period = 1e6 / true_rate, t_read = (read_ms + jitter_ms * (lcg_u() * 2 - 1)) * 1000.0;
    ppg_out_sample out[PPG_FE_MAX_OUT_PER_BURST]; ip_ppg_status ps; auralis_inference_status st;
    double e; unsigned long je = 0; int eof_raw = 0;
    while (fscanf(fe, "%lf", &e) == 1) {
        int64_t t_eda = (int64_t)(je + 1) * 250000;
        for (; t_read <= (double)t_eda; t_read += (read_ms + jitter_ms * (lcg_u() * 2 - 1)) * 1000.0) {   /* reads up to this tick */
            while (!eof_raw) {                              /* produce samples up to t_read */
                if (!have_next) { if (fscanf(fr, "%u", &rnext) != 1) { eof_raw = 1; break; } have_next = 1; }
                double ts = 1000.0 + (double)k_next * period;
                if (ts > t_read) break;
                if (nf < 16) fifo[nf++] = rnext; else if (ovf < 15) ovf++;
                have_next = 0; k_next++;
            }
            int m = ppg_fe_push_burst(&FE, fifo, nf, ovf, ovf >= 15, (int64_t)t_read, out, PPG_FE_MAX_OUT_PER_BURST);
            for (int i = 0; i < m; i++) ip_push_bvp(&IP, &out[i]);
            nf = 0; ovf = 0;
        }
        read_acc8(fa, &IP.cfg);
        if (je == cal0) ip_begin_calibration(&IP);
        ip_ppg_status_from_frontend(&FE, &ps);
        eda_sample s; s.raw_us = s.conductance_us = (float)e; s.invalid = 0;
        if (ip_push_eda(&IP, &s, t_eda, &ps, &st)) print_window(&st, ps.flat_railed);
        je++;
    }
    print_summary();
    fprintf(stderr, "ppg_rate_hz %.5f locked %d plausible %d bursts %lu samples %lu outputs %lu contact_invalid %lu "
            "saturated %lu overflow_events %lu timing_resyncs %lu\n", ppg_fe_rate_hz(&FE), FE.locked, FE.plausible,
            FE.diag.bursts, FE.diag.samples, FE.diag.outputs, FE.diag.contact_invalid_samples, FE.diag.saturated_samples,
            FE.diag.overflow_events, FE.diag.timing_resyncs);
    return 0;
}

static int cmd_peaks(int argc, char **argv) {
    if (argc < 3) return 2;
    FILE *f = fopen(argv[2], "r"); if (!f) return 2;
    int n, dist; double prom;
    if (fscanf(f, "%d %d %lf", &n, &dist, &prom) != 3 || n < 1 || n > FE_N_BVP) return 2;
    static float x[FE_N_BVP]; static unsigned short pk[FE_MAX_PEAKS];
    for (int i = 0; i < n; i++) { double v; if (fscanf(f, "%lf", &v) != 1) return 2; x[i] = (float)v; }
    int m = fe_find_peaks(x, n, dist, (float)prom, pk);
    for (int i = 0; i < m; i++) printf("%d\n", pk[i]);
    return 0;
}

int main(int argc, char **argv) {
    if (argc < 2) { fprintf(stderr, "usage: pipeline_replay replay|max30100|peaks ...\n"); return 2; }
    if (!strcmp(argv[1], "replay")) return cmd_replay(argc, argv);
    if (!strcmp(argv[1], "max30100")) return cmd_max30100(argc, argv);
    if (!strcmp(argv[1], "peaks")) return cmd_peaks(argc, argv);
    return 2;
}
