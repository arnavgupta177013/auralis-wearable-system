/*
 * reliability_tests.c - deterministic host tests for the embedded reliability layer: reliability state management,
 * calibration lifecycle, bounded sensor recovery, progress watchdog logic, reset history, alert management and the
 * actuator permission decision (reliability_manager.h, alert_manager.h, progress_watchdog.h) on top of the
 * production inference pipeline (inference_pipeline.h, unchanged arithmetic).
 *
 * Every input is SYNTHETIC with a virtual clock. These tests check software behaviour only. They are not evidence
 * about sensors, the ESP32 watchdog hardware, actuator electronics, skin or physiology.
 *
 *   usage: reliability_tests <group>   groups: state calibration sensors watchdog alerts actuator timer integration
 *                                              invariants flat-ppg integrity all
 *          reliability_tests fixture       synthetic device-status records (documentation fixture, AUR1 lines)
 *          reliability_tests status-max    the longest possible device-status record (line-length check)
 *          reliability_tests status-p4     records of the retired as-designed P4 (battery divider fitted, firmware 0.6.0
 *                                          record shape: kept so that the validator keeps accepting earlier logs)
 *          reliability_tests status-p4-as-built   records of the as-built P4 (no battery divider: interlock always held)
 *   output: "PASS <name>" / "FAIL <name>: <detail>" per check; exit code = number of failures (capped at 100).
 */
#ifdef _MSC_VER
#pragma warning(disable: 4127)
#endif
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <math.h>
#include "../inference_pipeline.h"
#include "../ppg_frontend.h"
#include "../reliability_manager.h"
#include "../alert_manager.h"
#include "../actuator_output.h"
#include "../progress_watchdog.h"
#include "../device_verification.h"
#include "../status_indicator.h"

static int g_fail = 0, g_pass = 0;
#define CHECK(name, cond, ...) do { if (cond) { g_pass++; printf("PASS %s\n", name); } \
    else { g_fail++; printf("FAIL %s: ", name); printf(__VA_ARGS__); printf("\n"); } } while (0)

#ifndef M_PI
#define M_PI 3.14159265358979323846
#endif

/* ------------------------------------------------------------------ synthetic generators (as pipeline_unit_tests.c) */
static unsigned long g_rng = 12345UL;
static double urand(void) { g_rng = g_rng * 1103515245UL + 12345UL; return (double)((g_rng >> 8) & 0xFFFFFF) / 16777216.0; }
static double nrand(void) { double u = urand() + 1e-12, v = urand(); return sqrt(-2.0 * log(u)) * cos(2.0 * M_PI * v); }
static double pulse_shape(double t, double hr) {
    double ph = fmod(t * hr / 60.0, 1.0), d = ph - 0.2;
    return ph < 0.2 ? exp(-0.5 * (d / 0.06) * (d / 0.06)) : exp(-0.5 * (d / 0.2) * (d / 0.2));
}
static double eda_value(double t, double level, double scr_every_s, double amp) {
    double v = level + 0.0005 * nrand();
    if (scr_every_s > 0) { double ph = fmod(t, scr_every_s); v += amp * (1.0 - exp(-ph / 0.7)) * exp(-ph / 3.0) * 2.0; }
    return v;
}

/* ------------------------------------------------------------------ integrated session (sketch glue, simulated) */
typedef struct {
    inference_pipeline ip; ip_ppg_status ps; reliability_manager rm; alert_manager am;
    long n_bvp, n_eda; int64_t t_us; uint32_t ms0;
    double hr, eda_level, scr_every, scr_amp, motion_g;
    int bvp_ok, eda_ok, low_freq_bvp, flat_bvp, reset_next, ppg_fault, eda_fault;
    int const_bvp;                     /* BVP exactly constant (= bvp_offset): stuck / repeated sample             */
    double amp, noise, bvp_gain, bvp_offset;   /* pulse amplitude, noise SD; gain/offset applied when gain != 0 */
    auralis_inference_status last; int got, n_windows; int cmd;
    /* observations */
    uint32_t on_run_ms, max_on_run_ms, min_gap_ms, last_off_ms; int was_on, ever_on;
    long commanded_steps, policy_steps;
    unsigned transitions_seen[REL_STATE_COUNT];   /* bit mask of "to" states per "from" state */
} sess;

static uint32_t ss_now(const sess *s) { return s->ms0 + (uint32_t)(s->t_us / 1000); }

static void ss_init_ex(sess *s, int hw, int diag, uint32_t consecutive_resets, uint32_t ms0) {
    memset(s, 0, sizeof *s);
    ip_config c; ip_default_config(&c); c.imu_present = 1;
    ip_init(&s->ip, &c);
    s->ps.clock_locked = 1; s->ps.rate_plausible = 1; s->ps.flat_railed = 0; s->ps.rate_hz = 64.0f;
    s->ps.last_contact_loss_us = s->ps.last_saturation_us = s->ps.last_discontinuity_us = INT64_MIN;
    s->amp = 300.0; s->noise = 2.0;
    s->hr = 66; s->eda_level = 2.0; s->scr_every = 30; s->scr_amp = 0.05; s->motion_g = 0.01; s->bvp_ok = 1; s->eda_ok = 1;
    s->ms0 = ms0;
    rel_init(&s->rm, consecutive_resets ? REL_RESET_ABNORMAL : REL_RESET_POWER_ON, consecutive_resets, 1, ms0);
    am_init(&s->am, NULL, hw, diag, ms0);
    s->min_gap_ms = 0xFFFFFFFFu;
}
static void ss_init(sess *s) { ss_init_ex(s, 1, 0, 0, 1000u); }

static void ss_observe(sess *s, rel_state before) {
    if (s->rm.state != before) s->transitions_seen[before] |= 1u << s->rm.state;
    uint32_t now = ss_now(s);
    if (s->cmd) {
        if (!s->was_on) {
            if (s->ever_on) { uint32_t g = now - s->last_off_ms; if (g < s->min_gap_ms) s->min_gap_ms = g; }
            s->on_run_ms = 0;
        } else s->on_run_ms += 250;
        if (s->on_run_ms > s->max_on_run_ms) s->max_on_run_ms = s->on_run_ms;
        s->commanded_steps++; s->ever_on = 1;
    } else if (s->was_on) s->last_off_ms = now;
    if (s->am.policy_on) s->policy_steps++;
    s->was_on = s->cmd;
}

/* one 250 ms EDA period: BVP (16), motion (8), EDA (1), then the reliability and alert services. */
static int ss_step(sess *s) {
    for (int k = 0; k < 16; k++) {
        double t = s->n_bvp / 64.0;
        int64_t tb = (int64_t)s->n_bvp * PPG_FE_GRID_US;
        if (s->ppg_fault) { /* sensor silent: no samples, no events (stale) */ }
        else if (s->bvp_ok) {
            ppg_out_sample o; o.t_us = tb; o.flags = s->reset_next ? PPG_OUT_RESET : 0; s->reset_next = 0;
            if (s->const_bvp) o.value = (float)s->bvp_offset;
            else {
                o.value = s->flat_bvp ? (float)(s->noise * nrand()) : (float)(s->low_freq_bvp ? 300.0 * sin(2 * M_PI * 0.3 * t) : s->amp * pulse_shape(t, s->hr)) + (float)(s->noise * nrand());
                if (s->bvp_gain != 0.0) o.value = (float)(s->bvp_gain * o.value + s->bvp_offset);
            }
            ip_push_bvp(&s->ip, &o);
        } else { s->ps.last_contact_loss_us = tb; ip_note_ppg_invalid(&s->ip); }
        s->n_bvp++;
    }
    for (int k = 0; k < 8; k++) ip_push_motion(&s->ip, (float)(1.0 + s->motion_g * nrand()));
    eda_sample e; double t = s->n_eda / 4.0;
    int valid = s->eda_ok && !s->eda_fault;
    e.raw_us = (float)eda_value(t, s->eda_level, s->scr_every, s->scr_amp);
    e.conductance_us = valid ? e.raw_us : NAN; e.invalid = valid ? 0 : EDA_INVALID_NO_CONTACT;
    s->n_eda++; s->t_us = (int64_t)s->n_eda * 250000;
    uint32_t now = ss_now(s);
    rel_state before = s->rm.state;
    s->got = ip_push_eda(&s->ip, &e, s->t_us, &s->ps, &s->last);
    rel_note_eda_sample(&s->rm, &s->ip, valid, now);
    if (s->got) {
        s->n_windows++;
        rel_on_window(&s->rm, &s->ip, &s->ps, &s->last, now);
        am_context c = am_context_from(&s->rm, &s->ip);
        am_on_window(&s->am, &c, &s->last, now);
    }
    rel_service(&s->rm, &s->ip, &s->ps, s->t_us, now);
    am_context c = am_context_from(&s->rm, &s->ip);
    s->cmd = am_service(&s->am, &c, now);
    ss_observe(s, before);
    return s->got;
}
static void ss_run(sess *s, double seconds) { long n = (long)(seconds * 4); for (long i = 0; i < n; i++) ss_step(s); }
static auralis_inference_status ss_next_window(sess *s) { while (!ss_step(s)) {} return s->last; }
static void ss_zero_done(sess *s) { ss_step(s); rel_set_startup_complete(&s->rm, &s->ip, ss_now(s)); }
/* boot -> zero step -> warm-up -> calibration -> a few windows */
static void ss_ready(sess *s) { ss_init(s); ss_zero_done(s); ss_run(s, 60 + 300 + 10); }
static void ss_stress(sess *s, int on) { s->hr = on ? 112 : 66; s->scr_every = on ? 5 : 30; s->scr_amp = on ? 0.15 : 0.05; }

/* simulated MAX30100 fault: silence (the sketch declares it after 2 s), then recovery with a discontinuity */
static void ss_ppg_fault(sess *s, int on) {
    uint32_t now = ss_now(s);
    if (on) { s->ppg_fault = 1; rsh_fault(&s->rm.ppg, now); }
    else {
        s->ppg_fault = 0;
        rsh_recovery_result(&s->rm.ppg, 1, now);
        s->ps.last_discontinuity_us = s->t_us; s->reset_next = 1;
        rsh_data_ok(&s->rm.ppg);
    }
}

/* ================================================================== state management */
static void test_state(void) {
    static sess s; static inference_pipeline ip0; ip_config c; ip_default_config(&c); ip_init(&ip0, &c);

    g_rng = 101; ss_init(&s);
    CHECK("boot_state_is_startup", s.rm.state == REL_STARTUP && !rel_inference_eligible(&s.rm), "state %d", s.rm.state);
    ss_run(&s, 5);
    CHECK("startup_holds_until_zero_step_completes", s.rm.state == REL_STARTUP, "state %s", REL_STATE_NAMES[s.rm.state]);
    rel_set_startup_complete(&s.rm, &s.ip, ss_now(&s));
    CHECK("startup_to_calibration_required", s.rm.state == REL_CALIBRATION_REQUIRED, "state %s", REL_STATE_NAMES[s.rm.state]);
    ss_run(&s, 50);
    CHECK("calibration_required_during_warmup", s.rm.state == REL_CALIBRATION_REQUIRED && s.ip.phase == AURALIS_PHASE_WARMUP,
          "state %s phase %d", REL_STATE_NAMES[s.rm.state], s.ip.phase);
    ss_run(&s, 15);
    CHECK("calibrating_after_warmup", s.rm.state == REL_CALIBRATING, "state %s", REL_STATE_NAMES[s.rm.state]);
    int ready_early = 0; for (int k = 0; k < 4 * 285; k++) { ss_step(&s); if (s.rm.state == REL_MONITORING_READY) ready_early = 1; }   /* calibration ends at 360 s */
    CHECK("not_ready_during_calibration", !ready_early, "ready during calibration");
    ss_run(&s, 15);
    CHECK("monitoring_ready_after_accepted_calibration", s.rm.state == REL_MONITORING_READY && s.last.inference == AURALIS_INFERENCE_VALID &&
          rel_calibration_valid(&s.ip), "state %s inference %d", REL_STATE_NAMES[s.rm.state], s.last.inference);

    /* PPG contact loss: DEGRADED in the same EDA period, before any window is produced */
    ss_next_window(&s); s.bvp_ok = 0; ss_step(&s);
    CHECK("signal_loss_degrades_immediately", s.rm.state == REL_DEGRADED_SIGNAL && s.got == 0 && s.rm.loss_now,
          "state %s got %d", REL_STATE_NAMES[s.rm.state], s.got);
    ss_run(&s, 3); s.bvp_ok = 1;
    int saw_recovery = 0, ready_k = -1;
    for (int k = 0; k < 15; k++) { ss_next_window(&s); if (s.rm.state == REL_RECOVERY) saw_recovery = 1;
        if (s.rm.state == REL_MONITORING_READY) { ready_k = k; break; } }
    CHECK("recovery_state_while_filters_settle", saw_recovery, "no recovery state");
    CHECK("ready_again_only_after_valid_window", ready_k > 0 && s.last.inference == AURALIS_INFERENCE_VALID, "k %d", ready_k);
    CHECK("calibration_kept_through_signal_loss", rel_calibration_valid(&s.ip) && s.rm.cal_accepted == 1, "accepted %u", s.rm.cal_accepted);

    /* sensor fault -> SENSOR_FAULT -> (never directly READY) -> RECOVERY -> READY */
    ss_ppg_fault(&s, 1); ss_step(&s);
    CHECK("sensor_fault_state", s.rm.state == REL_SENSOR_FAULT && (rel_faults(&s.rm) & REL_F_PPG_SENSOR), "state %s", REL_STATE_NAMES[s.rm.state]);
    ss_run(&s, 10); ss_ppg_fault(&s, 0); ss_step(&s);
    CHECK("fault_cleared_goes_to_recovery_not_ready", s.rm.state != REL_MONITORING_READY && s.rm.state != REL_SENSOR_FAULT,
          "state %s", REL_STATE_NAMES[s.rm.state]);
    ss_run(&s, 60);
    CHECK("ready_after_sensor_recovery", s.rm.state == REL_MONITORING_READY, "state %s", REL_STATE_NAMES[s.rm.state]);
    CHECK("fault_never_jumped_to_ready", !(s.transitions_seen[REL_SENSOR_FAULT] & (1u << REL_MONITORING_READY)), "seen 0x%X",
          s.transitions_seen[REL_SENSOR_FAULT]);

    /* repeated fault sequences */
    int cycles_ok = 1;
    for (int k = 0; k < 20; k++) {
        ss_ppg_fault(&s, 1); ss_run(&s, 3);
        if (s.rm.state != REL_SENSOR_FAULT) cycles_ok = 0;
        ss_ppg_fault(&s, 0); ss_run(&s, 50);
        if (s.rm.state != REL_MONITORING_READY) cycles_ok = 0;
    }
    CHECK("repeated_fault_cycles_recover_each_time", cycles_ok && s.rm.ppg.faults == 21 && s.rm.ppg.recoveries == 21,
          "faults %u recoveries %u state %s", s.rm.ppg.faults, s.rm.ppg.recoveries, REL_STATE_NAMES[s.rm.state]);
    CHECK("integrated_runs_make_no_illegal_transitions", s.rm.illegal_transitions == 0, "%u", s.rm.illegal_transitions);

    /* EDA zero step repeated: pipeline restart -> STARTUP */
    { ip_config cc = s.ip.cfg; ip_init(&s.ip, &cc); } rel_note_pipeline_restart(&s.rm, &s.ip, ss_now(&s));
    CHECK("pipeline_restart_returns_to_startup", s.rm.state == REL_STARTUP && s.rm.last_invalidation == REL_INV_PIPELINE_RESTART,
          "state %s inv %d", REL_STATE_NAMES[s.rm.state], s.rm.last_invalidation);

    /* guard: every transition outside the table is refused; every allowed one (READY with its preconditions) works */
    { static reliability_manager rm; static inference_pipeline ipr; ip_init(&ipr, &c);
      ipr.phase = AURALIS_PHASE_RUNNING; ipr.cal_state = AURALIS_CAL_VALID; ipr.fe.calibrated = 1;
      int refused_ok = 1, allowed_ok = 1, n_allowed = 0, n_refused = 0;
      for (int f = 0; f < REL_STATE_COUNT; f++) for (int t = 0; t < REL_STATE_COUNT; t++) {
          if (f == t) continue;
          rel_init(&rm, REL_RESET_POWER_ON, 0, 1, 0); rm.state = (rel_state)f; rm.startup_complete = 1; rm.window_class = REL_WC_VALID;
          uint32_t ill = rm.illegal_transitions;
          int r = rel_transition(&rm, &ipr, (rel_state)t, 5);
          if (REL_ALLOWED[f] & REL_B(t)) { n_allowed++; if (!r || rm.state != (rel_state)t) allowed_ok = 0; }
          else { n_refused++; if (r || rm.state != (rel_state)f || rm.illegal_transitions != ill + 1) refused_ok = 0; }
      }
      CHECK("every_allowed_transition_succeeds", allowed_ok && n_allowed == 60, "allowed %d", n_allowed);
      CHECK("every_other_transition_refused", refused_ok && n_refused == 30, "refused %d", n_refused);
      rel_init(&rm, REL_RESET_POWER_ON, 0, 1, 0); rm.state = REL_WARMUP; rm.startup_complete = 1; rm.window_class = REL_WC_SETTLING;
      CHECK("ready_refused_without_valid_window", !rel_transition(&rm, &ipr, REL_MONITORING_READY, 1) && rm.state == REL_WARMUP, "state %d", rm.state);
      rm.window_class = REL_WC_VALID; ipr.fe.calibrated = 0;
      CHECK("ready_refused_without_valid_calibration", !rel_transition(&rm, &ipr, REL_MONITORING_READY, 1), "state %d", rm.state);
      ipr.fe.calibrated = 1; rm.ppg.fault = 1;
      CHECK("ready_refused_with_sensor_fault", !rel_transition(&rm, &ipr, REL_MONITORING_READY, 1), "state %d", rm.state);
      rm.ppg.fault = 0; rm.loss_now = 1;
      CHECK("ready_refused_with_signal_loss", !rel_transition(&rm, &ipr, REL_MONITORING_READY, 1), "state %d", rm.state);
      { int ok2 = 1; for (int f = 0; f < REL_STATE_COUNT; f++) if (f != REL_LATCHED_FAULT &&
            (!(REL_ALLOWED[f] & REL_B(REL_LATCHED_FAULT)) || (f != REL_SENSOR_FAULT && !(REL_ALLOWED[f] & REL_B(REL_SENSOR_FAULT))))) ok2 = 0;
        CHECK("every_state_can_reach_fault_and_latch", ok2, "table"); }
    }

    /* latched fault after repeated abnormal resets */
    g_rng = 102; ss_init_ex(&s, 1, 0, REL_LATCH_ABNORMAL_RESETS, 0); ss_zero_done(&s); ss_run(&s, 400);
    CHECK("repeated_abnormal_resets_latch", s.rm.state == REL_LATCHED_FAULT && (rel_faults(&s.rm) & REL_F_LATCHED) && s.commanded_steps == 0,
          "state %s cmd %ld", REL_STATE_NAMES[s.rm.state], s.commanded_steps);
    CHECK("latch_survives_valid_calibration", rel_calibration_valid(&s.ip) && s.rm.state == REL_LATCHED_FAULT, "state %s", REL_STATE_NAMES[s.rm.state]);
    rel_cmd_result r = rel_cmd_clear_latch(&s.rm, &s.ip, ss_now(&s));
    CHECK("latch_clear_requires_fresh_calibration", r == REL_CMD_ACCEPTED && !rel_calibration_valid(&s.ip) &&
          s.rm.state == REL_CALIBRATION_REQUIRED && s.rm.last_invalidation == REL_INV_LATCH_CLEARED,
          "r %d state %s", r, REL_STATE_NAMES[s.rm.state]);
    CHECK("latch_clear_when_not_latched", rel_cmd_clear_latch(&s.rm, &s.ip, ss_now(&s)) == REL_CMD_NOT_LATCHED, "r");
    ss_run(&s, 380);
    CHECK("ready_after_latch_clear_and_recalibration", s.rm.state == REL_MONITORING_READY && s.rm.cal_accepted == 2, "state %s acc %u",
          REL_STATE_NAMES[s.rm.state], s.rm.cal_accepted);
    g_rng = 103; ss_init_ex(&s, 1, 0, REL_LATCH_ABNORMAL_RESETS - 1, 0); ss_zero_done(&s); ss_run(&s, 380);
    CHECK("below_latch_threshold_operates", s.rm.state == REL_MONITORING_READY, "state %s", REL_STATE_NAMES[s.rm.state]);
}

/* ================================================================== calibration lifecycle */
static void test_calibration(void) {
    static sess s;
    g_rng = 201; ss_ready(&s);
    CHECK("calibration_accepted_outcome", s.rm.cal_accepted == 1 && s.rm.last_cal_outcome == REL_CAL_OUTCOME_ACCEPTED, "acc %u", s.rm.cal_accepted);

    /* progress reporting */
    g_rng = 202; ss_init(&s); ss_zero_done(&s); ss_run(&s, 61);
    float p0 = ip_calibration_progress(&s.ip); ss_run(&s, 150); float p1 = ip_calibration_progress(&s.ip);
    CHECK("calibration_progress_reported", s.rm.state == REL_CALIBRATING && p0 >= 0.0f && p0 < 0.05f && fabsf(p1 - 0.5f) < 0.03f,
          "p0 %.3f p1 %.3f", p0, p1);
    { static sess u; ss_ready(&u); CHECK("calibration_progress_nan_outside_calibration", isnan(ip_calibration_progress(&u.ip)), "progress"); }

    /* rejection: state, reasons, safe automatic restart, no eligible window */
    g_rng = 203; ss_init(&s); s.scr_amp = 0; s.scr_every = 0; ss_zero_done(&s); ss_run(&s, 60 + 300 + 2);
    CHECK("rejected_calibration_state_and_reason", s.rm.state == REL_CALIBRATION_REJECTED && (s.rm.last_rejection_flags & AURALIS_CAL_EDA_FLAT) &&
          s.rm.cal_rejected == 1, "state %s flags 0x%X", REL_STATE_NAMES[s.rm.state], s.rm.last_rejection_flags);
    CHECK("rejection_restarts_calibration_safely", s.ip.phase == AURALIS_PHASE_CALIBRATING && s.ip.diag.cal_attempts == 2 &&
          !rel_calibration_valid(&s.ip), "phase %d attempts %lu", s.ip.phase, s.ip.diag.cal_attempts);
    { int any_valid = 0; for (int k = 0; k < 40; k++) { ss_next_window(&s); if (s.last.inference == AURALIS_INFERENCE_VALID) any_valid = 1; }
      CHECK("no_eligible_window_after_rejection", !any_valid, "valid window"); }
    s.scr_amp = 0.05; s.scr_every = 30; ss_run(&s, 620);
    CHECK("retry_accepted_after_conditions_improve", s.rm.state == REL_MONITORING_READY && s.rm.cal_accepted == 1 &&
          s.rm.last_cal_outcome == REL_CAL_OUTCOME_ACCEPTED, "state %s", REL_STATE_NAMES[s.rm.state]);

    /* manual recalibration command and its result codes */
    g_rng = 204; ss_init(&s);
    CHECK("recal_refused_during_startup", rel_cmd_request_recalibration(&s.rm, &s.ip, 0) == REL_CMD_REFUSED_STARTUP, "r");
    s.eda_ok = 0; ss_zero_done(&s); ss_run(&s, 1);
    CHECK("recal_deferred_without_eda", rel_cmd_request_recalibration(&s.rm, &s.ip, 0) == REL_CMD_AFTER_WARMUP, "phase %d", s.ip.phase);
    s.eda_ok = 1; ss_run(&s, 60 + 300 + 10);
    rel_cmd_result r = rel_cmd_request_recalibration(&s.rm, &s.ip, ss_now(&s));
    CHECK("recal_accepted_from_ready", r == REL_CMD_ACCEPTED && !rel_calibration_valid(&s.ip) && s.rm.last_invalidation == REL_INV_MANUAL_REQUEST,
          "r %d", r);
    ss_step(&s);
    CHECK("recal_state_calibrating", s.rm.state == REL_CALIBRATING, "state %s", REL_STATE_NAMES[s.rm.state]);
    CHECK("recal_refused_while_calibrating", rel_cmd_request_recalibration(&s.rm, &s.ip, 0) == REL_CMD_ALREADY_CALIBRATING, "r");
    ss_run(&s, 310);
    CHECK("recal_completes_with_new_baseline", s.rm.state == REL_MONITORING_READY && s.rm.cal_accepted == 2, "state %s acc %u",
          REL_STATE_NAMES[s.rm.state], s.rm.cal_accepted);

    /* category 1: brief PPG loss -> windows withheld, calibration kept */
    g_rng = 205; ss_ready(&s); unsigned long att = s.ip.diag.cal_attempts;
    s.bvp_ok = 0; ss_run(&s, 5); s.bvp_ok = 1; ss_run(&s, 60);
    CHECK("cat1_brief_ppg_loss_keeps_calibration", rel_calibration_valid(&s.ip) && s.ip.diag.cal_attempts == att && s.rm.state == REL_MONITORING_READY,
          "state %s", REL_STATE_NAMES[s.rm.state]);

    /* category 2: discontinuity (sensor re-initialisation) -> filter restart and the existing 36 s settle, calibration kept */
    g_rng = 206; ss_ready(&s); ss_next_window(&s); att = s.ip.diag.cal_attempts;
    s.ps.last_discontinuity_us = s.t_us; s.reset_next = 1;
    { int first_ok = -1; for (int k = 1; k <= 12; k++) { ss_next_window(&s); if (s.last.inference == AURALIS_INFERENCE_VALID) { first_ok = k; break; } }
      CHECK("cat2_reinit_restarts_filters_with_existing_settle", first_ok >= 7, "first eligible after %d windows", first_ok); }
    CHECK("cat2_reinit_keeps_calibration", rel_calibration_valid(&s.ip) && s.ip.diag.cal_attempts == att, "attempts %lu", s.ip.diag.cal_attempts);

    /* temporary EDA interruption (10 s): EDA filter restart (70 s), calibration kept */
    g_rng = 207; ss_ready(&s); att = s.ip.diag.cal_attempts;
    s.eda_ok = 0; ss_run(&s, 10); s.eda_ok = 1;
    CHECK("temporary_eda_loss_degraded_not_invalidated", s.rm.state != REL_MONITORING_READY && rel_calibration_valid(&s.ip), "state %s",
          REL_STATE_NAMES[s.rm.state]);
    ss_run(&s, 80);
    CHECK("temporary_eda_loss_recovers_without_recalibration", s.rm.state == REL_MONITORING_READY && s.ip.diag.cal_attempts == att &&
          s.rm.cal_invalidations == 0, "state %s inv %u", REL_STATE_NAMES[s.rm.state], s.rm.cal_invalidations);

    /* boundary: 239 invalid samples keep the baseline, 240 discard it */
    g_rng = 208; ss_ready(&s); s.eda_ok = 0; for (int k = 0; k < (int)REL_CAL_INVALIDATE_EDA_SAMPLES - 1; k++) ss_step(&s);
    CHECK("eda_loss_below_limit_keeps_calibration", rel_calibration_valid(&s.ip) && s.rm.cal_invalidations == 0, "inv %u", s.rm.cal_invalidations);
    ss_step(&s);
    CHECK("cat3_prolonged_eda_loss_invalidates", !rel_calibration_valid(&s.ip) && s.ip.cal_state == AURALIS_CAL_NONE &&
          s.rm.cal_invalidations == 1 && s.rm.last_invalidation == REL_INV_PROLONGED_EDA_LOSS && s.rm.state == REL_CALIBRATION_REQUIRED,
          "state %s inv %u", REL_STATE_NAMES[s.rm.state], s.rm.cal_invalidations);
    /* no stale reuse: windows are NOT_READY until warm-up (60 s) + a complete new calibration (300 s) */
    s.eda_ok = 1; int valid_early = 0;
    for (int k = 0; k < 4 * 355; k++) { ss_step(&s); if (s.got && s.last.inference == AURALIS_INFERENCE_VALID) valid_early = 1; }
    CHECK("no_stale_calibration_reuse_after_invalidation", !valid_early && s.rm.state != REL_MONITORING_READY, "valid early %d state %s",
          valid_early, REL_STATE_NAMES[s.rm.state]);
    ss_run(&s, 30);
    CHECK("full_recalibration_after_invalidation", s.rm.state == REL_MONITORING_READY && s.rm.cal_accepted == 2, "state %s acc %u",
          REL_STATE_NAMES[s.rm.state], s.rm.cal_accepted);

    /* interruption during calibration: outcome INTERRUPTED, back to CALIBRATION_REQUIRED */
    g_rng = 209; ss_init(&s); ss_zero_done(&s); ss_run(&s, 120); s.eda_ok = 0; ss_run(&s, 0.5); s.eda_ok = 1; ss_step(&s);
    CHECK("calibration_interruption_reported", s.rm.last_cal_outcome == REL_CAL_OUTCOME_INTERRUPTED && s.rm.state == REL_CALIBRATION_REQUIRED,
          "outcome %d state %s", s.rm.last_cal_outcome, REL_STATE_NAMES[s.rm.state]);

    /* a reset never reuses a calibration: a fresh manager and pipeline start uncalibrated */
    g_rng = 210; ss_ready(&s); ss_init_ex(&s, 1, 0, 1, 0);
    CHECK("reset_requires_fresh_calibration", !rel_calibration_valid(&s.ip) && s.rm.state == REL_STARTUP, "state %d", s.rm.state);
}

/* ================================================================== bounded sensor recovery */
/* ================================================================== PPG acquisition integrity (ppg_integrity.h) */
/* Observation of one invalid-acquisition episode in an integrated session. detect = first step the manager left
   MONITORING_READY; withhold = first non-VALID window; counts after detection / after the first withheld window. */
typedef struct {
    double withhold_s, detect_s; uint32_t reasons; int valid_before, valid_after, ready_after_withhold, ready_after_detect;
    int cmd_after_detect; int64_t t_detect; rel_window_class wc_withhold;
} flat_obs;

static void flat_run(sess *s, double seconds, flat_obs *o) {
    int64_t t0 = s->t_us; memset(o, 0, sizeof *o); o->withhold_s = o->detect_s = -1;
    for (long i = 0; i < (long)(seconds * 4); i++) {
        int got = ss_step(s);
        if (o->detect_s < 0 && s->rm.state != REL_MONITORING_READY) { o->detect_s = (double)(s->t_us - t0) / 1e6; o->t_detect = s->t_us; }
        if (o->withhold_s < 0) {
            if (got && s->last.inference == AURALIS_INFERENCE_VALID) o->valid_before++;
            else if (got) { o->withhold_s = (double)(s->last.window_end_us - t0) / 1e6; o->reasons = s->last.reasons; o->wc_withhold = s->rm.window_class; }
        } else {
            if (got && s->last.inference == AURALIS_INFERENCE_VALID) o->valid_after++;
            if (s->rm.state == REL_MONITORING_READY) o->ready_after_withhold++;
        }
        if (o->detect_s >= 0) { if (s->rm.state == REL_MONITORING_READY) o->ready_after_detect++; if (s->cmd) o->cmd_after_detect++; }
    }
}

/* The previously observed failure, reproduced exactly (seed 77: calibrated, stress, then a flat mid-range PPG whose
   only content is broadband noise, for 120 s). Before ppg_integrity.h: withheld after 24.8 s, then 18 VALID windows
   with a noise-derived heart rate of 119-135 bpm and 342 steps back in MONITORING_READY. */
static void test_flat_ppg(void) {
    static sess s; g_rng = 77; ss_ready(&s);
    ss_stress(&s, 1); ss_run(&s, 60);
    CHECK("flat_ppg: ready before", s.rm.state == REL_MONITORING_READY, "state %d", (int)s.rm.state);
    unsigned long cal_acc = s.rm.cal_accepted, cal_att = s.ip.diag.cal_attempts;
    s.flat_bvp = 1; flat_obs o; flat_run(&s, 120, &o);
    printf("INFO flat_ppg_withhold_latency_s %.1f detect_latency_s %.2f valid_windows_before %d reasons 0x%x\n",
           o.withhold_s, o.detect_s, o.valid_before, (unsigned)o.reasons);
    printf("INFO flat_ppg_after_withhold valid_windows %d of_120s ready_steps %d actuator_steps_after_detect %d "
           "(before the safeguard: 18 valid, 342 ready steps)\n", o.valid_after, o.ready_after_withhold, o.cmd_after_detect);
    CHECK("flat_ppg: detected within three integrity blocks (7.5 s)", o.detect_s >= 0 && o.detect_s <= 7.5, "detect %.2f", o.detect_s);
    CHECK("flat_ppg: withheld within one window step of detection", o.withhold_s >= 0 && o.withhold_s <= o.detect_s + 5.0, "withhold %.1f", o.withhold_s);
    CHECK("flat_ppg: withheld for missing pulse evidence", (o.reasons & AURALIS_R_PPG_NO_PULSE_EVIDENCE) != 0, "reasons 0x%x", (unsigned)o.reasons);
    CHECK("flat_ppg: not reported as contact loss", (o.reasons & AURALIS_R_PPG_CONTACT) == 0, "reasons 0x%x", (unsigned)o.reasons);
    CHECK("flat_ppg: first withheld window classed as signal loss (not settling)", o.wc_withhold == REL_WC_DEGRADED_LOSS, "wc %d", (int)o.wc_withhold);
    CHECK("flat_ppg: no VALID window afterwards", o.valid_after == 0, "valid %d", o.valid_after);
    CHECK("flat_ppg: never MONITORING_READY afterwards", o.ready_after_detect == 0 && o.ready_after_withhold == 0, "ready %d/%d", o.ready_after_detect, o.ready_after_withhold);
    CHECK("flat_ppg: actuator never commanded afterwards", o.cmd_after_detect == 0, "cmd %d", o.cmd_after_detect);
    CHECK("flat_ppg: signal loss reported while flat", s.rm.loss_now && s.rm.state == REL_DEGRADED_SIGNAL, "loss %d state %d", s.rm.loss_now, (int)s.rm.state);
    CHECK("flat_ppg: calibration kept (no re-calibration)", s.rm.cal_accepted == cal_acc && s.ip.diag.cal_attempts == cal_att && rel_calibration_valid(&s.ip),
          "acc %u att %lu", (unsigned)s.rm.cal_accepted, s.ip.diag.cal_attempts);
}

/* --- block statistics through the real acquisition layer (raw codes -> ppg_frontend.h -> 64 Hz) --- */
typedef struct { unsigned long pass, fail, none; double rmin, rmax; } blk_stats;

/* raw codes at fs: dc - amp * pulse + sd * noise (or a repeating pattern), FIFO reads every 40 +- 10 ms. The first
   4 blocks (filter settle) are not scored, as the pipeline withholds them anyway. */
static void chain_blocks(double fs, double dc, double sd, double amp, double hr, double secs,
                         const uint32_t *pattern, int plen, blk_stats *b) {
    static ppg_frontend fe; ppg_fe_config c; ppg_fe_default_config(&c); ppg_fe_init(&fe, &c);
    ppg_integrity pi; ppgi_init(&pi); fe_bvp_filter f; memset(&f, 0, sizeof f);
    double t_read = 0.04; long k = 0, nout = 0; uint32_t buf[16]; ppg_out_sample out[PPG_FE_MAX_OUT_PER_BURST];
    memset(b, 0, sizeof *b); b->rmin = 1e300; b->rmax = -1.0;
    while (t_read < secs) {
        int n = 0;
        while ((double)k / fs <= t_read && n < 16) {
            double t = (double)k / fs, v = pattern ? (double)pattern[k % plen] : dc - amp * pulse_shape(t, hr) + sd * nrand();
            long q = lround(v); if (q < 0) q = 0; if (q > 65535) q = 65535;
            buf[n++] = (uint32_t)q; k++;
        }
        int m = ppg_fe_push_burst(&fe, buf, n, 0, 0, (int64_t)(t_read * 1e6), out, PPG_FE_MAX_OUT_PER_BURST);
        for (int i = 0; i < m; i++) {
            if (out[i].flags & PPG_OUT_RESET) { f.started = 0; ppgi_reset_segment(&pi); }
            ppgi_push(&pi, out[i].value, fe_bvp_step(&f, out[i].value));
            if (++nout % PPGI_BLOCK_BVP_N == 0) {
                ppgi_verdict v = ppgi_close_block(&pi, (int64_t)(t_read * 1e6));
                if (nout <= 4 * PPGI_BLOCK_BVP_N) continue;
                if (v == PPGI_PASS) b->pass++; else if (v == PPGI_FAIL) b->fail++; else b->none++;
                if (v != PPGI_NONE) { if (pi.last_ratio < b->rmin) b->rmin = pi.last_ratio; if (pi.last_ratio > b->rmax) b->rmax = pi.last_ratio; }
            }
        }
        t_read += 0.040 + 0.010 * (urand() * 2 - 1);
    }
}

/* block ratios of a 64 Hz sequence fed straight to the integrity accumulator (with the frozen band-pass) */
static void grid_blocks(double gain, double offset, double amp, double sd, double hr, double secs, unsigned long seed,
                        blk_stats *b, float *ratios, int max_r) {
    ppg_integrity pi; ppgi_init(&pi); fe_bvp_filter f; memset(&f, 0, sizeof f);
    memset(b, 0, sizeof *b); b->rmin = 1e300; b->rmax = -1.0; g_rng = seed; int nr = 0;
    for (long n = 0; n < (long)(secs * 64); n++) {
        float x = (float)(gain * (amp * pulse_shape(n / 64.0, hr) + sd * nrand()) + offset);
        ppgi_push(&pi, x, fe_bvp_step(&f, x));
        if ((n + 1) % PPGI_BLOCK_BVP_N == 0) {
            ppgi_verdict v = ppgi_close_block(&pi, n);
            if (n < 4 * PPGI_BLOCK_BVP_N) continue;
            if (v == PPGI_PASS) b->pass++; else if (v == PPGI_FAIL) b->fail++; else b->none++;
            if (pi.last_ratio < b->rmin) b->rmin = pi.last_ratio;
            if (pi.last_ratio > b->rmax) b->rmax = pi.last_ratio;
            if (ratios && nr < max_r) ratios[nr++] = pi.last_ratio;
        }
    }
}

static void test_integrity(void) {
    /* --- the pure decision and block bookkeeping --- */
    CHECK("integrity: ratio exactly at the limit has no pulse evidence", !ppgi_block_has_pulse(1.0, 6, 1.0, 1), "eq");
    CHECK("integrity: ratio just above the limit has pulse evidence", ppgi_block_has_pulse(nextafter(1.0, 2.0), 6, 1.0, 1), "above");
    CHECK("integrity: no broadband noise at all (constant / linear input) fails", !ppgi_block_has_pulse(5.0, 160, 0.0, 158), "sd0");
    CHECK("integrity: no pulse-band power fails", !ppgi_block_has_pulse(0.0, 160, 1.0, 158), "sy0");
    CHECK("integrity: empty or non-finite sums fail", !ppgi_block_has_pulse(1.0, 0, 1.0, 1) && !ppgi_block_has_pulse(1.0, 6, 1.0, 0) &&
          !ppgi_block_has_pulse(NAN, 6, 1.0, 1) && !ppgi_block_has_pulse(1.0, 6, NAN, 1), "nan");
    {
        ppg_integrity p; ppgi_init(&p); g_rng = 901;
        for (int i = 0; i < PPGI_BLOCK_MIN_N - 1; i++) ppgi_push(&p, (float)nrand(), (float)nrand());
        ppgi_verdict v = ppgi_close_block(&p, 1000);
        CHECK("integrity: block below the minimum sample count is not evaluated", v == PPGI_NONE && p.last_fail_us == INT64_MIN && p.blocks_unevaluated == 1, "v %d", (int)v);
        for (int i = 0; i < PPGI_BLOCK_MIN_N; i++) ppgi_push(&p, (float)nrand(), 0.01f * (float)nrand());
        v = ppgi_close_block(&p, 2000);
        CHECK("integrity: block at the minimum sample count is evaluated", v == PPGI_FAIL && p.last_fail_us == 2000 && ppgi_failing(&p), "v %d", (int)v);
        for (int i = 0; i < 100; i++) ppgi_push(&p, (float)nrand(), 0.01f * (float)nrand());
        ppgi_reset_segment(&p);
        CHECK("integrity: a filter reset restarts the block", p.ny == 0 && p.nd == 0 && p.nx == 0, "ny %u", (unsigned)p.ny);
        /* through the pipeline: a RESET-flagged sample, a grid gap and an invalid period all restart the block */
        static inference_pipeline ip; ip_config c; ip_default_config(&c); ip_init(&ip, &c);
        ppg_out_sample o; o.flags = 0; o.value = 1.0f;
        for (int i = 0; i < 50; i++) { o.t_us = (int64_t)i * PPG_FE_GRID_US; ip_push_bvp(&ip, &o); }
        o.t_us = 50 * (int64_t)PPG_FE_GRID_US; o.flags = PPG_OUT_RESET; ip_push_bvp(&ip, &o); int r1 = ip.pi.ny == 1 && ip.pi.nx == 1;
        o.flags = 0; o.t_us = 60 * (int64_t)PPG_FE_GRID_US; ip_push_bvp(&ip, &o); int r2 = ip.pi.ny == 1 && ip.pi.nx == 1;
        ip_note_ppg_invalid(&ip); int r3 = ip.pi.ny == 0 && ip.pi.nx == 0;
        CHECK("integrity: pipeline restarts the block at RESET, grid gap and invalid period", r1 && r2 && r3, "r %d %d %d", r1, r2, r3);
    }
    /* --- the white-noise expectation equals the frozen band-pass noise gain --- */
    {
        fe_bvp_filter f; memset(&f, 0, sizeof f); f.started = 1; double g = 0;
        for (int i = 0; i < 20000; i++) { float y = fe_bvp_step(&f, i == 0 ? 1.0f : 0.0f); g += (double)y * y; }
        blk_stats b; double mean = 0; { static float r[1300]; grid_blocks(1.0, 1000.0, 0.0, 2.0, 66, 3000, 903, &b, r, 1300);
            int n = (int)(b.pass + b.fail); for (int i = 0; i < n && i < 1300; i++) mean += r[i]; mean /= (n < 1300 ? n : 1300); }
        printf("INFO integrity_noise_gain_sum_h2 %.5f white_noise_ratio_mean %.4f max %.4f blocks %lu\n", g, mean, b.rmax, b.pass + b.fail);
        CHECK("integrity: band-pass noise gain is 0.0914 (documented constant)", fabs(g - 0.0914) < 5e-4, "g %.5f", g);
        CHECK("integrity: white-noise ratio averages the noise gain (+-10 %)", fabs(mean / g - 1.0) < 0.10, "mean %.4f", mean);
        CHECK("integrity: white noise at 64 Hz never shows pulse evidence", b.pass == 0 && b.fail > 1000, "pass %lu", b.pass);
    }
    /* --- broadband noise through the real acquisition layer: rates within the plausibility window, sub-LSB to 10 codes --- */
    {
        double fss[] = { 76, 100, 124 }, sds[] = { 0.3, 1.0, 3.0, 10.0 }; unsigned long pass = 0, fail = 0, none = 0; double rmax = 0;
        g_rng = 905;
        for (int i = 0; i < 3; i++) for (int j = 0; j < 4; j++) {
            blk_stats b; chain_blocks(fss[i], 30000, sds[j], 0, 66, 900, NULL, 0, &b);
            pass += b.pass; fail += b.fail; none += b.none; if (b.rmax > rmax) rmax = b.rmax;
        }
        printf("INFO integrity_null_chain blocks %lu max_ratio %.4f unevaluated %lu\n", pass + fail, rmax, none);
        CHECK("integrity: quantised noise through ppg_frontend never shows pulse evidence", pass == 0 && fail > 4000, "pass %lu fail %lu", pass, fail);
        uint32_t stuck[1] = { 31000 }, rep[4] = { 30000, 30003, 29998, 30001 };
        blk_stats b; chain_blocks(100, 0, 0, 0, 0, 120, stuck, 1, &b);
        CHECK("integrity: stuck raw code (repeated sample) never shows pulse evidence", b.pass == 0 && b.fail > 30, "pass %lu fail %lu", b.pass, b.fail);
        chain_blocks(100, 0, 0, 0, 0, 120, rep, 4, &b);
        CHECK("integrity: repeated FIFO burst pattern never shows pulse evidence", b.pass == 0 && b.fail > 30, "pass %lu fail %lu max %.3f", b.pass, b.fail, b.rmax);
    }
    /* --- the root cause: the frozen beat rules accept band-passed noise with a plausible heart rate --- */
    {
        int accepted = 0, gate_rejects_all = 1; float hr_lo = 1e9f, hr_hi = -1e9f;
        for (int sd_i = 0; sd_i < 10; sd_i++) {
            g_rng = 1000UL + (unsigned long)sd_i; fe_bvp_filter f; memset(&f, 0, sizeof f);
            ppg_integrity p; ppgi_init(&p); static float w[FE_N_BVP]; long n0 = 6 * 64;
            for (long n = 0; n < n0 + FE_N_BVP; n++) {
                float x = (float)(30000.0 + 3.0 * nrand()), y = fe_bvp_step(&f, x);
                if (n >= n0) { w[n - n0] = y; ppgi_push(&p, x, y); if ((n - n0 + 1) % PPGI_BLOCK_BVP_N == 0 && ppgi_close_block(&p, n) != PPGI_FAIL) gate_rejects_all = 0; }
            }
            int nb; float q; float hr = fe_hr_window(w, FE_N_BVP, &nb, &q);
            if (isfinite(hr) && (double)q >= AURALIS_PPG_QUALITY_MIN && nb >= AURALIS_MIN_BEATS_PER_WINDOW) {
                accepted++; if (hr < hr_lo) hr_lo = hr; if (hr > hr_hi) hr_hi = hr;
            }
        }
        printf("INFO integrity_root_cause noise_windows_passing_frozen_beat_rules %d of 10 hr_bpm %.1f..%.1f\n", accepted, accepted ? hr_lo : 0.0f, accepted ? hr_hi : 0.0f);
        CHECK("integrity: root cause reproduced (frozen beat rules accept pure noise)", accepted >= 1 && hr_lo >= 40.0f && hr_hi <= 180.0f, "accepted %d", accepted);
        CHECK("integrity: every block of those noise windows lacks pulse evidence", gate_rejects_all, "gate");
    }
    /* --- genuine pulses: DC offsets, gains, heart rates, low amplitude (synthetic) --- */
    {
        double dcs[] = { 12000, 30000, 60000 }, amps[] = { 20, 400 }, hrs[] = { 50, 72, 150 }; unsigned long pass = 0, fail = 0; double rmin = 1e300;
        g_rng = 907;
        for (int i = 0; i < 3; i++) for (int j = 0; j < 2; j++) for (int h = 0; h < 3; h++) {
            blk_stats b; chain_blocks(100, dcs[i], 2.0, amps[j], hrs[h], 120, NULL, 0, &b);
            pass += b.pass; fail += b.fail; if (b.rmin < rmin) rmin = b.rmin;
        }
        printf("INFO integrity_pulse_chain blocks %lu min_ratio %.3f (amplitude >= 10 x noise SD)\n", pass + fail, rmin);
        CHECK("integrity: pulses through ppg_frontend at any DC offset / amplitude / heart rate pass every block", fail == 0 && pass > 700, "fail %lu", fail);
        blk_stats b5; grid_blocks(1.0, 0.0, 5.0, 1.0, 66, 600, 909, &b5, NULL, 0);
        blk_stats b2; grid_blocks(1.0, 0.0, 1.0, 1.0, 66, 600, 909, &b2, NULL, 0);
        printf("INFO integrity_low_amplitude amp_5x_noise pass %lu fail %lu min %.3f | amp_1x_noise pass %lu fail %lu max %.3f\n",
               b5.pass, b5.fail, b5.rmin, b2.pass, b2.fail, b2.rmax);
        CHECK("integrity: low-amplitude pulse at 5 x noise SD passes every block", b5.fail == 0, "fail %lu min %.3f", b5.fail, b5.rmin);
        CHECK("integrity: pulse at 1 x noise SD (noise-dominated) fails every block", b2.pass == 0, "pass %lu", b2.pass);
        static float r1[240], r2[240], r3[240]; blk_stats a1, a2, a3;
        grid_blocks(1.0, 0.0, 30.0, 2.0, 80, 600, 911, &a1, r1, 240);
        grid_blocks(1e-3, 5.0, 30.0, 2.0, 80, 600, 911, &a2, r2, 240);
        grid_blocks(50.0, -40000.0, 30.0, 2.0, 80, 600, 911, &a3, r3, 240);
        double worst = 0; for (int i = 0; i < 230; i++) { double d2 = fabs(r2[i] / r1[i] - 1), d3 = fabs(r3[i] / r1[i] - 1); if (d2 > worst) worst = d2; if (d3 > worst) worst = d3; }
        CHECK("integrity: ratio invariant to gain and DC offset (rel 1e-3)", worst < 1e-3 && a1.fail == a2.fail && a1.fail == a3.fail, "worst %.2e", worst);
    }
    /* --- integrated: constant mid-range PPG (repeated identical samples) --- */
    {
        static sess s; g_rng = 921; ss_ready(&s);
        s.const_bvp = 1; s.bvp_offset = -30000.0; flat_obs o; flat_run(&s, 120, &o);
        CHECK("integrity: constant PPG withheld for missing pulse evidence, never ready, actuator off",
              (o.reasons & AURALIS_R_PPG_NO_PULSE_EVIDENCE) && o.valid_after == 0 && o.ready_after_detect == 0 && o.cmd_after_detect == 0 && o.detect_s <= 7.5,
              "reasons 0x%x valid %d ready %d det %.1f", (unsigned)o.reasons, o.valid_after, o.ready_after_detect, o.detect_s);
    }
    /* --- integrated: near-flat PPG with noise at other levels and seeds (not the reproduction's) --- */
    {
        double sds[] = { 0.5, 50.0 }; int bad = 0;
        for (int i = 0; i < 2; i++) {
            static sess s; g_rng = 931UL + (unsigned long)i; ss_ready(&s); s.noise = sds[i];
            s.flat_bvp = 1; flat_obs o; flat_run(&s, 180, &o);
            if (o.valid_after || o.ready_after_detect || o.cmd_after_detect || o.detect_s < 0 || o.detect_s > 7.5) bad++;
        }
        CHECK("integrity: near-flat noisy PPG (SD 0.5 and 50) never READY, never VALID", bad == 0, "bad %d", bad);
    }
    /* --- integrated: stale PPG (sensor silent) is handled by the stale rule; integrity blocks are not evaluated --- */
    {
        static sess s; g_rng = 941; ss_ready(&s);
        unsigned long f0 = s.ip.pi.blocks_fail, n0 = s.ip.pi.blocks_unevaluated;
        s.ppg_fault = 1; ss_run(&s, 10);
        CHECK("integrity: silent sensor -> stale loss, blocks unevaluated (no false integrity event)",
              s.rm.loss_now && s.rm.state != REL_MONITORING_READY && s.ip.pi.blocks_fail == f0 && s.ip.pi.blocks_unevaluated >= n0 + 3,
              "loss %d fail %lu unev %lu", s.rm.loss_now, s.ip.pi.blocks_fail - f0, s.ip.pi.blocks_unevaluated - n0);
    }
    /* --- integrated: signal loss during an active alert; no stale reactivation --- */
    {
        static sess s; g_rng = 951; ss_ready(&s); ss_stress(&s, 1);
        long guard = 0; while (s.am.state != AM_ACTIVE && guard++ < 4L * 600) ss_step(&s);
        CHECK("integrity: alert active before the loss", s.am.state == AM_ACTIVE, "am %d", (int)s.am.state);
        uint32_t resumed = s.am.alerts_resumed, started = s.am.alerts_started;
        s.flat_bvp = 1; flat_obs o; flat_run(&s, 60, &o);
        CHECK("integrity: active alert ended and actuator off from detection (<= 7.5 s)",
              o.detect_s >= 0 && o.detect_s <= 7.5 && o.cmd_after_detect == 0 && s.am.state != AM_ACTIVE, "det %.1f cmd %d am %d", o.detect_s, o.cmd_after_detect, (int)s.am.state);
        int64_t t_rec = s.t_us; s.flat_bvp = 0; int cmd_early = 0; double first_cmd = -1, first_ready = -1;
        for (long i = 0; i < 4L * 240; i++) {
            ss_step(&s); double dt = (double)(s.t_us - t_rec) / 1e6;
            if (s.cmd && dt < 36.0) cmd_early++;
            if (s.cmd && first_cmd < 0) first_cmd = dt;
            if (s.rm.state == REL_MONITORING_READY && first_ready < 0) first_ready = dt;
        }
        printf("INFO integrity_alert_recovery first_ready_s %.1f first_actuator_s %.1f\n", first_ready, first_cmd);
        CHECK("integrity: no actuator within the PPG event horizon after recovery", cmd_early == 0, "early %d", cmd_early);
        CHECK("integrity: the suspended alert is not resumed (a new episode needs fresh evidence)",
              s.am.alerts_resumed == resumed && (first_cmd < 0 || (s.am.alerts_started > started && first_cmd >= first_ready + 5.0 * (AM_FRESH_VALID_WINDOWS - 1))),
              "resumed %u started %u first_cmd %.1f ready %.1f", s.am.alerts_resumed, s.am.alerts_started, first_cmd, first_ready);
    }
    /* --- integrated: repeated invalid recovery attempts (20 s pulse / 10 s flat) --- */
    {
        static sess s; g_rng = 961; ss_ready(&s); ss_stress(&s, 1);
        int valid = 0, ready = 0, cmd = 0;
        s.flat_bvp = 1; ss_run(&s, 10);
        for (int c = 0; c < 6; c++) {
            s.flat_bvp = 0;
            for (int i = 0; i < 80; i++) { if (ss_step(&s) && s.last.inference == AURALIS_INFERENCE_VALID) valid++; ready += s.rm.state == REL_MONITORING_READY; cmd += s.cmd; }
            s.flat_bvp = 1;
            for (int i = 0; i < 40; i++) { if (ss_step(&s) && s.last.inference == AURALIS_INFERENCE_VALID) valid++; ready += s.rm.state == REL_MONITORING_READY; cmd += s.cmd; }
        }
        CHECK("integrity: intermittent valid pulse shorter than the horizon never re-arms monitoring", valid == 0 && ready == 0 && cmd == 0,
              "valid %d ready %d cmd %d", valid, ready, cmd);
    }
    /* --- integrated: recovery with a valid pulse; calibration preserved; horizon respected --- */
    {
        static sess s; g_rng = 971; ss_ready(&s);
        unsigned long att = s.ip.diag.cal_attempts; uint32_t acc = s.rm.cal_accepted;
        s.flat_bvp = 1; ss_run(&s, 60);
        int64_t last_fail = s.ip.pi.last_fail_us, t_rec = s.t_us; s.flat_bvp = 0;
        double first_ready = -1; int64_t first_valid_end = INT64_MIN;
        for (long i = 0; i < 4L * 120 && first_ready < 0; i++) {
            if (ss_step(&s) && s.last.inference == AURALIS_INFERENCE_VALID && first_valid_end == INT64_MIN) first_valid_end = s.last.window_end_us;
            if (s.rm.state == REL_MONITORING_READY) first_ready = (double)(s.t_us - t_rec) / 1e6;
        }
        last_fail = s.ip.pi.last_fail_us;
        printf("INFO integrity_recovery ready_after_s %.1f first_valid_after_last_fail_s %.1f\n", first_ready,
               first_valid_end == INT64_MIN ? -1.0 : (double)(first_valid_end - last_fail) / 1e6);
        CHECK("integrity: monitoring resumes with a valid pulse within horizon + 2 window steps (46 s)", first_ready > 0 && first_ready <= 46.0, "ready %.1f", first_ready);
        CHECK("integrity: first VALID window ends at least one PPG horizon after the last failed block",
              first_valid_end != INT64_MIN && first_valid_end - last_fail >= IP_PPG_HORIZON_US, "dt %lld", (long long)(first_valid_end - last_fail));
        CHECK("integrity: calibration preserved through the episode (no re-calibration)", s.ip.diag.cal_attempts == att && s.rm.cal_accepted == acc && rel_calibration_valid(&s.ip),
              "att %lu acc %u", s.ip.diag.cal_attempts, (unsigned)s.rm.cal_accepted);
    }
    /* --- integrated: legitimate low-amplitude pulses and other gains / offsets stay READY --- */
    {
        double amps[] = { 30.0, 10.0 }, noises[] = { 2.0, 1.0 }, gains[] = { 0.0, 1e-3 }, offs[] = { 0.0, -12.0 }; int bad = 0;
        for (int i = 0; i < 2; i++) {
            static sess s; g_rng = 981UL + (unsigned long)i; ss_init(&s); s.amp = amps[i]; s.noise = noises[i]; s.bvp_gain = gains[i]; s.bvp_offset = offs[i];
            ss_zero_done(&s); ss_run(&s, 60 + 300 + 10);
            unsigned long f0 = s.ip.pi.blocks_fail; int ready = 0, n = 0;
            for (long k = 0; k < 4L * 300; k++) { ss_step(&s); n++; ready += s.rm.state == REL_MONITORING_READY; }
            if (s.ip.pi.blocks_fail != f0 || ready != n) bad++;
        }
        CHECK("integrity: low-amplitude pulses (10-15 x noise SD, gain 1e-3, offsets) stay READY with no failed block", bad == 0, "bad %d", bad);
    }
    /* --- integrated: flat PPG through warm-up and calibration --- */
    {
        static sess s; g_rng = 991; ss_init(&s); s.flat_bvp = 1; ss_zero_done(&s);
        int ready = 0, valid = 0;
        for (long k = 0; k < 4L * (60 + 300 + 60); k++) { if (ss_step(&s) && s.last.inference == AURALIS_INFERENCE_VALID) valid++; ready += s.rm.state == REL_MONITORING_READY; }
        printf("INFO integrity_flat_during_calibration cal_state %d cal_result 0x%x attempts %lu\n", (int)s.ip.cal_state, (unsigned)s.ip.cal_result, s.ip.diag.cal_attempts);
        CHECK("integrity: flat PPG from boot through calibration: never READY, never VALID", ready == 0 && valid == 0, "ready %d valid %d", ready, valid);
    }
    /* --- timing: event horizon boundary and block / window alignment --- */
    {
        static sess s; g_rng = 995; ss_ready(&s);
        fe_window w; memset(&w, 0, sizeof w); w.hr_mean = 70.0f; w.ppg_quality = 1.0f; w.n_beats = 35; w.eda_range = 0.1f; w.eda_mean_raw = 2.0f;
        w.eda_slope_rel = 0.0f; w.scr_count_rel = 1.0f; auralis_inference_status st;
        int64_t T = s.t_us; s.ip.pi.last_fail_us = T;
        ip__window(&s.ip, T + IP_PPG_HORIZON_US - 1, &w, 0.0f, &s.ps, &st); int in = (st.reasons & AURALIS_R_PPG_NO_PULSE_EVIDENCE) != 0;
        ip__window(&s.ip, T + IP_PPG_HORIZON_US, &w, 0.0f, &s.ps, &st); int out = (st.reasons & AURALIS_R_PPG_NO_PULSE_EVIDENCE) != 0;
        CHECK("integrity: withheld 1 us before the horizon, not at it", in && !out, "in %d out %d", in, out);
        static sess u; g_rng = 996; ss_ready(&u); int aligned = 1;
        for (int k = 0; k < 200; k++) {
            unsigned long b0 = u.ip.pi.blocks_pass + u.ip.pi.blocks_fail + u.ip.pi.blocks_unevaluated;
            int got = ss_step(&u);
            unsigned long b1 = u.ip.pi.blocks_pass + u.ip.pi.blocks_fail + u.ip.pi.blocks_unevaluated;
            if (got && b1 != b0 + 1) aligned = 0;
        }
        CHECK("integrity: every window tick closes an integrity block first", aligned, "aligned");
        /* onset phase sweep: flat onset at each EDA tick of a block */
        double worst = 0; int bad = 0;
        for (int ph = 0; ph < PPGI_BLOCK_EDA_N; ph++) {
            static sess v; g_rng = 1100UL + (unsigned long)ph; ss_ready(&v); for (int k = 0; k < ph; k++) ss_step(&v);
            v.flat_bvp = 1; flat_obs o; flat_run(&v, 30, &o);
            if (o.detect_s < 0 || o.cmd_after_detect || o.valid_after) bad++;
            if (o.detect_s > worst) worst = o.detect_s;
        }
        printf("INFO integrity_onset_phase_sweep worst_detect_latency_s %.2f\n", worst);
        CHECK("integrity: detection within 7.5 s at every onset phase", bad == 0 && worst <= 7.5, "bad %d worst %.2f", bad, worst);
    }
}

static void test_sensors(void) {
    rel_sensor_health h; rsh_init(&h);
    for (int k = 0; k < (int)REL_EDA_FAULT_FRAMES - 1; k++) rsh_comm_error(&h, REL_EDA_FAULT_FRAMES, 100);
    CHECK("comm_errors_below_limit_no_fault", !h.fault, "fault");
    rsh_comm_error(&h, REL_EDA_FAULT_FRAMES, 100);
    CHECK("comm_error_limit_declares_fault", h.fault && h.faults == 1 && rsh_recovery_due(&h, 100), "fault %d", h.fault);
    uint32_t t = 100, want[] = { 2000, 4000, 8000, 16000, 32000, 32000, 32000 }; int bo_ok = 1;
    for (int k = 0; k < 7; k++) {
        if (!rsh_recovery_due(&h, t)) bo_ok = 0;
        rsh_recovery_result(&h, 0, t);
        if (h.next_attempt_ms - t != want[k] || rsh_recovery_due(&h, t + want[k] - 1)) bo_ok = 0;
        t += want[k];
    }
    CHECK("retry_backoff_doubles_and_caps", bo_ok, "backoff");
    CHECK("needs_attention_after_limit", h.needs_attention && h.consecutive_failures == 7, "fails %u", h.consecutive_failures);
    CHECK("no_polling_during_backoff", !rsh_poll_allowed(&h), "poll");
    rsh_recovery_result(&h, 1, t);
    CHECK("reinit_success_awaits_data", h.fault && h.awaiting_data && rsh_poll_allowed(&h) && !rsh_recovery_due(&h, t + 100000), "await");
    rsh_fault(&h, t + 2000);
    CHECK("silence_after_reinit_counts_failure", h.fault && !h.awaiting_data && h.consecutive_failures == 8, "fails %u", h.consecutive_failures);
    rsh_recovery_result(&h, 1, t + 40000); rsh_data_ok(&h);
    CHECK("data_confirms_recovery", !h.fault && !h.needs_attention && h.recoveries == 1 && h.backoff_ms == REL_SENSOR_RETRY_BASE_MS,
          "fault %d rec %u", h.fault, h.recoveries);

    /* bounded attempts over 10 min of a permanently missing sensor, serviced every 20 ms */
    rsh_init(&h); rsh_fault(&h, 0); long polls = 0;
    for (uint32_t now = 0; now < 600000; now += 20) { if (rsh_recovery_due(&h, now)) rsh_recovery_result(&h, 0, now); if (rsh_poll_allowed(&h)) polls++; }
    CHECK("retries_bounded_under_permanent_fault", h.attempts >= 18 && h.attempts <= 24 && polls == 0, "attempts %u polls %ld", h.attempts, polls);

    /* back-off schedule across the 32-bit millisecond wrap */
    rsh_init(&h); uint32_t w = 0xFFFFF000u; rsh_fault(&h, w); rsh_recovery_result(&h, 0, w);
    CHECK("retry_schedule_exact_across_wrap", !rsh_recovery_due(&h, w + 1999u) && rsh_recovery_due(&h, w + 2000u), "next %u", h.next_attempt_ms);

    /* integrated: EDA front end fault keeps the calibration while short, inhibits everything */
    static sess s; g_rng = 301; ss_ready(&s);
    s.eda_fault = 1; rsh_fault(&s.rm.eda, ss_now(&s)); ss_run(&s, 5);
    CHECK("eda_sensor_fault_state", s.rm.state == REL_SENSOR_FAULT && s.commanded_steps == 0, "state %s", REL_STATE_NAMES[s.rm.state]);
    s.eda_fault = 0; rsh_recovery_result(&s.rm.eda, 1, ss_now(&s)); rsh_data_ok(&s.rm.eda); ss_run(&s, 80);
    CHECK("eda_sensor_recovery_without_recalibration", s.rm.state == REL_MONITORING_READY && s.rm.cal_accepted == 1, "state %s",
          REL_STATE_NAMES[s.rm.state]);
    /* repeated acquisition failures: 50 short MAX30100 faults never leave a sensor flagged or the state stuck */
    int stuck = 0; for (int k = 0; k < 50; k++) { ss_ppg_fault(&s, 1); ss_run(&s, 1); ss_ppg_fault(&s, 0); ss_run(&s, 45);
        if (s.rm.state != REL_MONITORING_READY) stuck++; }
    CHECK("repeated_acquisition_failures_recover", stuck == 0 && !s.rm.ppg.needs_attention && s.rm.ppg.faults == 50, "stuck %d faults %u", stuck,
          s.rm.ppg.faults);
}

/* ================================================================== progress watchdog and reset history */
static void test_watchdog(void) {
    progress_watchdog pw; pw_init(&pw, PW_CP_ACQUISITION, 0);
    int feeds = 0, bad = 0;
    for (uint32_t t = 0; t < 60000; t += 20) { pw_mark(&pw, PW_CP_PPG_SERVICE, t); if (t % 250 == 0) pw_mark(&pw, PW_CP_EDA_TICK, t);
        if (pw_check(&pw, t)) feeds++; else bad++; }
    CHECK("feeds_while_acquisition_progresses", bad == 0 && feeds == 3000 && pw.stall_events == 0, "bad %d", bad);
    /* marks on a 20 ms loop grid at multiples of 250 ms: every 500 ms (lcm) */
    CHECK("max_gap_observed", pw.max_gap_ms[PW_CP_EDA_TICK] == 500 && pw.max_gap_ms[PW_CP_PPG_SERVICE] == 20, "gaps %u %u",
          pw.max_gap_ms[PW_CP_EDA_TICK], pw.max_gap_ms[PW_CP_PPG_SERVICE]);
    /* simulated processing stall: the loop keeps running (PPG polled) but no EDA tick is processed */
    uint32_t first_withheld = 0;
    for (uint32_t t = 60000; t < 70000; t += 20) { pw_mark(&pw, PW_CP_PPG_SERVICE, t); if (!pw_check(&pw, t) && !first_withheld) first_withheld = t; }
    CHECK("partial_stall_withholds_feed", first_withheld == 59500 + PW_STALE_MS,
          "first withheld %u", first_withheld);
    CHECK("stall_counted_once", pw.stall_events == 1 && pw.stalled_mask == (1u << PW_CP_EDA_TICK), "events %u mask 0x%X", pw.stall_events, pw.stalled_mask);
    { uint32_t twdt_ms = 5000; uint32_t worst = PW_STALE_MS + twdt_ms;
      CHECK("worst_case_detection_bound_documented", worst == 7500 && PW_STALE_MS > 1600 + 500, "worst %u", worst); }
    pw_mark(&pw, PW_CP_EDA_TICK, 70000);
    CHECK("feed_resumes_after_progress", pw_check(&pw, 70000) && pw.stalled_mask == 0, "mask 0x%X", pw.stalled_mask);
    /* complete hang: nothing marked */
    CHECK("hang_withholds_feed", !pw_check(&pw, 70000 + PW_STALE_MS) && pw.stall_events == 2, "events %u", pw.stall_events);
    /* mode change: newly required checkpoints start fresh, removed ones are ignored */
    pw_require(&pw, 1u << PW_CP_DIAG_STEP, 80000);
    CHECK("required_set_change_grace", pw_check(&pw, 80000 + PW_STALE_MS - 1) && !pw_check(&pw, 80000 + PW_STALE_MS), "grace");
    pw_require(&pw, 0, 90000);
    CHECK("empty_required_set_never_feeds", !pw_check(&pw, 90000), "fed with nothing required");
    /* millisecond wrap */
    pw_init(&pw, PW_CP_ACQUISITION, 0xFFFFFF00u); int wrap_ok = 1;
    for (uint32_t k = 0; k < 2000; k++) { uint32_t t = 0xFFFFFF00u + k * 20u; pw_mark(&pw, PW_CP_PPG_SERVICE, t); pw_mark(&pw, PW_CP_EDA_TICK, t);
        if (!pw_check(&pw, t)) wrap_ok = 0; }
    CHECK("feeding_exact_across_ms_wrap", wrap_ok && pw.max_gap_ms[PW_CP_EDA_TICK] == 20, "wrap");

    /* reset history */
    rel_reset_record r; memset(&r, 0xA5, sizeof r);
    CHECK("garbage_record_detected", !rel_reset_record_valid(&r), "valid garbage");
    uint32_t n = rel_reset_record_update(&r, REL_RESET_ABNORMAL);
    CHECK("first_abnormal_reset_counts_one", n == 1 && rel_reset_record_valid(&r) && r.boots == 1, "n %u", n);
    n = rel_reset_record_update(&r, REL_RESET_OTHER);
    CHECK("other_reset_keeps_count", n == 1 && r.boots == 2, "n %u", n);
    rel_reset_record_update(&r, REL_RESET_ABNORMAL); n = rel_reset_record_update(&r, REL_RESET_ABNORMAL);
    CHECK("consecutive_abnormal_resets_counted", n == 3 && r.total_abnormal == 3, "n %u", n);
    { reliability_manager rm; rel_init(&rm, REL_RESET_ABNORMAL, n, 1, 0);
      CHECK("latch_from_reset_count", rm.latched && (rel_faults(&rm) & REL_F_LATCHED), "latched %d", rm.latched); }
    rel_reset_record_clear_consecutive(&r);
    CHECK("healthy_uptime_clears_consecutive", r.consecutive_abnormal == 0 && r.total_abnormal == 3 && rel_reset_record_valid(&r), "c %u", r.consecutive_abnormal);
    r.total_abnormal ^= 4u;
    CHECK("corrupted_record_detected", !rel_reset_record_valid(&r), "corruption missed");
    n = rel_reset_record_update(&r, REL_RESET_ABNORMAL);
    CHECK("corrupted_record_restarts", n == 1 && r.total_abnormal == 1, "n %u", n);
    n = rel_reset_record_update(&r, REL_RESET_POWER_ON);
    CHECK("power_on_clears_history", n == 0 && r.boots == 1 && r.total_abnormal == 0, "n %u", n);
    { reliability_manager rm; rel_init(&rm, REL_RESET_POWER_ON, 0, 1, 0); inference_pipeline ipx; ip_config c; ip_default_config(&c); ip_init(&ipx, &c);
      ip_ppg_status ps; memset(&ps, 0, sizeof ps); ps.last_contact_loss_us = ps.last_saturation_us = ps.last_discontinuity_us = INT64_MIN;
      rel_service(&rm, &ipx, &ps, 0, REL_HEALTHY_UPTIME_MS - 1);
      int before = rm.healthy_uptime_reached; rel_service(&rm, &ipx, &ps, 0, REL_HEALTHY_UPTIME_MS);
      CHECK("healthy_uptime_flag_at_threshold", !before && rm.healthy_uptime_reached, "flag %d %d", before, rm.healthy_uptime_reached); }
}

/* ================================================================== alert management (context-driven) */
static am_context ctx_ready(void) { am_context c; memset(&c, 0, sizeof c); c.state = REL_MONITORING_READY; c.window_valid = 1; c.cal_valid = 1; return c; }
static auralis_inference_status win_st(int valid, int smoothed) {
    auralis_inference_status st; memset(&st, 0, sizeof st);
    st.inference = valid ? AURALIS_INFERENCE_VALID : AURALIS_INFERENCE_WITHHELD; st.phase = AURALIS_PHASE_RUNNING;
    st.smoothed_alert = (uint8_t)(valid && smoothed); st.window_alert = st.smoothed_alert; st.reasons = valid ? 0u : AURALIS_R_PPG_LOW_QUALITY;
    return st;
}
/* feed a window and service at the same time */
static int aw(alert_manager *am, am_context c, int valid, int smoothed, uint32_t now) {
    if (!valid) { c.window_valid = 0; if (c.state == REL_MONITORING_READY) c.state = REL_DEGRADED_SIGNAL; }
    auralis_inference_status st = win_st(valid, smoothed);
    am_on_window(am, &c, &st, now);
    return am_service(am, &c, now);
}
/* service every step_ms from t0 to t1 with a fixed context; returns longest on run and shortest off gap */
static void as_run(alert_manager *am, am_context c, uint32_t t0, uint32_t t1, uint32_t step, uint32_t *max_on, uint32_t *min_gap, int *edges) {
    uint32_t on_start = 0, off_start = 0; int on = 0, seen_off = 0; *max_on = 0; *min_gap = 0xFFFFFFFFu; *edges = 0;
    for (uint32_t t = t0; (uint32_t)(t - t0) < (uint32_t)(t1 - t0); t += step) {
        int cmd = am_service(am, &c, t);
        if (cmd && !on) { on_start = t; (*edges)++; if (seen_off) { uint32_t g = t - off_start; if (g < *min_gap) *min_gap = g; } }
        if (!cmd && on) { uint32_t d = t - on_start; if (d > *max_on) *max_on = d; off_start = t; seen_off = 1; }
        on = cmd;
    }
}

static void test_alerts(void) {
    alert_manager am; am_context c = ctx_ready(); uint32_t t = 1000; int k;

    /* initiation needs AM_FRESH_VALID_WINDOWS valid windows since boot */
    am_init(&am, NULL, 1, 0, t);
    for (k = 0; k < AM_FRESH_VALID_WINDOWS - 1; k++) { aw(&am, c, 1, 1, t); t += 5000; }
    CHECK("no_alert_before_fresh_evidence", am.state == AM_IDLE && am.alerts_started == 0, "state %s", AM_STATE_NAMES[am.state]);
    int cmd = aw(&am, c, 1, 1, t);
    CHECK("alert_starts_on_valid_positive_window", am.state == AM_ACTIVE && am.alerts_started == 1 && cmd == 1, "state %s cmd %d",
          AM_STATE_NAMES[am.state], cmd);
    CHECK("active_alert_permitted_and_commanded", am_actuator_permitted(&am) && am.commanded_on && am.inhibit == 0, "inh 0x%X", am.inhibit);

    /* immediate signal loss: inhibited and off in the same service call; the episode never resumes */
    { am_context l = c; l.signal_loss = 1; l.state = REL_DEGRADED_SIGNAL; int off = am_service(&am, &l, t + 100);
      CHECK("signal_loss_turns_actuator_off_immediately", off == 0 && am.state == AM_INHIBITED && am.inhibit_fault &&
            (am.inhibit & AM_I_SIGNAL_LOSS), "cmd %d state %s", off, AM_STATE_NAMES[am.state]); }
    t += 5000; aw(&am, c, 1, 1, t);
    CHECK("fault_inhibited_alert_never_resumes", am.state == AM_COOLDOWN && am.alerts_resumed == 0, "state %s", AM_STATE_NAMES[am.state]);
    for (k = 0; k < 10; k++) { t += 5000; aw(&am, c, 1, 1, t); }
    CHECK("cooldown_blocks_new_alert", am.state == AM_COOLDOWN && am.alerts_started == 1, "state %s", AM_STATE_NAMES[am.state]);
    { uint32_t cs = am.cooldown_start_ms; am_service(&am, &c, cs + am.cfg.cooldown_ms - 1);
      int still = am.state == AM_COOLDOWN; am_service(&am, &c, cs + am.cfg.cooldown_ms);
      CHECK("cooldown_boundary_exact", still && am.state == AM_IDLE, "state %s", AM_STATE_NAMES[am.state]);
      t = cs + am.cfg.cooldown_ms; }
    t += 5000; aw(&am, c, 1, 1, t);
    CHECK("rearmed_after_cooldown", am.state == AM_ACTIVE && am.alerts_started == 2, "state %s", AM_STATE_NAMES[am.state]);

    /* quality-only withholding suspends and may resume the same episode */
    t += 5000; aw(&am, c, 0, 0, t);
    CHECK("quality_withholding_suspends", am.state == AM_INHIBITED && !am.inhibit_fault && !am.commanded_on, "state %s", AM_STATE_NAMES[am.state]);
    t += 5000; aw(&am, c, 1, 1, t);
    CHECK("quality_suspension_resumes_episode", am.state == AM_ACTIVE && am.alerts_resumed == 1 && am.alerts_started == 2, "state %s",
          AM_STATE_NAMES[am.state]);
    t += 5000; aw(&am, c, 1, 0, t);
    CHECK("negative_valid_window_ends_episode", am.state == AM_COOLDOWN && !am.rearm_needs_negative, "state %s", AM_STATE_NAMES[am.state]);

    /* dismissal: actuator off at once, monitoring continues, episode ends on a negative window, cooldown follows */
    am_init(&am, NULL, 1, 0, 0); t = 0; for (k = 0; k < 5; k++) { aw(&am, c, 1, 1, t); t += 5000; }
    CHECK("dismiss_returns_1_when_active", am_dismiss(&am, t) == 1 && am.state == AM_DISMISSED && !am.commanded_on, "state %s", AM_STATE_NAMES[am.state]);
    CHECK("dismissed_alert_not_commanded", am_service(&am, &c, t) == 0 && (am.inhibit & AM_I_NO_ACTIVE_ALERT), "inh 0x%X", am.inhibit);
    for (k = 0; k < 6; k++) { t += 5000; aw(&am, c, 1, 1, t); }
    CHECK("dismissal_holds_through_positive_windows", am.state == AM_DISMISSED && am.alerts_started == 1, "state %s", AM_STATE_NAMES[am.state]);
    t += 5000; aw(&am, c, 1, 0, t);
    CHECK("dismissed_episode_ends_on_negative", am.state == AM_COOLDOWN && am.dismissals == 1, "state %s", AM_STATE_NAMES[am.state]);
    CHECK("dismiss_without_alert_returns_0", am_dismiss(&am, t) == 0 && am.dismissals == 1, "dismissals %u", am.dismissals);
    /* dismissal ended by a fault: the same episode cannot re-alert before a negative window */
    am_init(&am, NULL, 1, 0, 0); t = 0; for (k = 0; k < 5; k++) { aw(&am, c, 1, 1, t); t += 5000; }
    am_dismiss(&am, t); { am_context f = c; f.state = REL_SENSOR_FAULT; f.window_valid = 0; am_service(&am, &f, t + 10); }
    CHECK("dismissal_ended_by_fault_needs_negative", am.state == AM_COOLDOWN && am.rearm_needs_negative, "state %s", AM_STATE_NAMES[am.state]);
    am_service(&am, &c, t + am.cfg.cooldown_ms + 10); t += am.cfg.cooldown_ms + 10;
    for (k = 0; k < 8; k++) { t += 5000; aw(&am, c, 1, 1, t); }
    CHECK("no_rearm_without_negative", am.state == AM_IDLE && am.alerts_started == 1, "state %s", AM_STATE_NAMES[am.state]);
    t += 5000; aw(&am, c, 1, 0, t); t += 5000; aw(&am, c, 1, 1, t);
    CHECK("rearm_after_negative", am.state == AM_ACTIVE && am.alerts_started == 2, "state %s", AM_STATE_NAMES[am.state]);

    /* bounded pattern: pulse length, hard cap, minimum interval, episode budget */
    am_init(&am, NULL, 1, 0, 0); t = 0; for (k = 0; k < 5; k++) { aw(&am, c, 1, 1, t); t += 5000; }
    { uint32_t mx, gap; int edges; uint32_t t0 = am.episode_start_ms;
      as_run(&am, c, t0, t0 + 59000, 10, &mx, &gap, &edges);
      CHECK("pulse_length_equals_configured_on_time", mx == am.cfg.pulse_on_ms && mx <= am.cfg.max_continuous_on_ms, "max on %u", mx);
      CHECK("minimum_interval_between_activations", gap >= am.cfg.min_off_ms, "min gap %u", gap);
      CHECK("activation_count_within_budget", edges == 12 && am.max_on_trips == 0, "edges %d", edges);
      am_service(&am, &c, t0 + am.cfg.alert_max_active_ms);
      CHECK("episode_budget_ends_alert", am.state == AM_COOLDOWN && am.budget_exhausted == 1 && am.rearm_needs_negative && !am.commanded_on,
            "state %s", AM_STATE_NAMES[am.state]); }
    am_init(&am, NULL, 1, 0, 0); am.cfg.pulse_on_ms = 9000; am.cfg.min_off_ms = 9000;   /* bypass validation: pattern bug */
    t = 0; for (k = 0; k < 5; k++) { aw(&am, c, 1, 1, t); t += 5000; }
    { uint32_t mx, gap; int edges; as_run(&am, c, t, t + 30000, 10, &mx, &gap, &edges);
      CHECK("hard_cap_limits_continuous_activation", mx == am.cfg.max_continuous_on_ms && am.max_on_trips >= 1, "max on %u trips %u", mx, am.max_on_trips); }
    { am_config bad; am_default_config(&bad); bad.pulse_on_ms = 5000; bad.max_continuous_on_ms = 2000; am_init(&am, &bad, 1, 0, 0);
      CHECK("invalid_config_falls_back_to_defaults", am.cfg.pulse_on_ms == 1000 && am.cfg.max_continuous_on_ms == 2000, "pulse %u", am.cfg.pulse_on_ms);
      am_config def; am_default_config(&def); CHECK("default_config_valid", am_config_valid(&def), "defaults invalid"); }

    /* rate limit: at most 4 starts per hour */
    { am_config rc; am_default_config(&rc); rc.cooldown_ms = 1000; rc.alert_max_active_ms = 1000; am_init(&am, &rc, 1, 0, 0); t = 0;
      for (k = 0; k < 5; k++) { aw(&am, c, 1, 1, t); t += 5000; }
      for (int e = 0; e < 6; e++) { aw(&am, c, 1, 0, t); t += 5000; aw(&am, c, 1, 0, t); t += 5000; aw(&am, c, 1, 1, t); t += 5000; }
      CHECK("rate_limit_caps_alert_starts", am.alerts_started == 4 && am.rate_limited >= 1, "started %u limited %u", am.alerts_started, am.rate_limited);
      uint32_t t_late = am.starts_ms[0] + rc.rate_window_ms; am_service(&am, &c, t_late);
      aw(&am, c, 1, 0, t_late + 1); aw(&am, c, 1, 1, t_late + 5001);
      CHECK("rate_limit_window_expires", am.alerts_started == 5, "started %u", am.alerts_started); }

    /* invalid windows never initiate an alert (exhaustive over 6-window validity / decision patterns) */
    { int viol = 0;
      for (unsigned m = 0; m < 4096; m++) {
          am_init(&am, NULL, 1, 0, 0); t = 0;
          for (k = 0; k < 5; k++) { aw(&am, c, 1, 0, t); t += 5000; }     /* fresh evidence, negative */
          for (int j = 0; j < 6; j++) {
              int valid = (m >> (2 * j)) & 1, pos = (m >> (2 * j + 1)) & 1; am_state before = am.state;
              int cmdj = aw(&am, c, valid, pos, t); t += 5000;
              if (!valid && (cmdj || (am.state == AM_ACTIVE && before != AM_ACTIVE) || am.state == AM_ACTIVE)) viol++;
          }
      }
      CHECK("invalid_window_never_starts_or_drives_alert", viol == 0, "%d violations", viol); }

    /* repeated positive / negative decisions: starts == ends + (active ? 1 : 0); never two starts within the cooldown */
    { am_init(&am, NULL, 1, 0, 0); t = 0; uint32_t last_start = 0; int close = 0; unsigned long r = 7;
      for (k = 0; k < 5000; k++) { r = r * 1103515245UL + 12345UL; int pos = ((r >> 16) & 3) != 0; uint32_t st0 = am.alerts_started;
          aw(&am, c, 1, pos, t); if (am.alerts_started != st0) { if (st0 && t - last_start < am.cfg.cooldown_ms) close++; last_start = t; } t += 5000; }
      int open = am.state == AM_ACTIVE || am.state == AM_INHIBITED || am.state == AM_DISMISSED;
      CHECK("alternating_decisions_bookkeeping", am.alerts_started == am.alerts_ended + (uint32_t)open && close == 0 && am.alerts_started > 10,
            "started %u ended %u close %d", am.alerts_started, am.alerts_ended, close); }

    /* reset while active: a new manager starts IDLE with no fresh evidence */
    am_init(&am, NULL, 1, 0, 0); t = 0; for (k = 0; k < 5; k++) { aw(&am, c, 1, 1, t); t += 5000; }
    int was_active = am.state == AM_ACTIVE; am_init(&am, NULL, 1, 0, t);
    CHECK("reset_while_active_starts_idle", was_active && am.state == AM_IDLE && !am.commanded_on && am.fresh_valid == 0, "state %s", AM_STATE_NAMES[am.state]);
    for (k = 0; k < 4; k++) { aw(&am, c, 1, 1, t); t += 5000; }
    CHECK("stale_alert_does_not_reactivate_after_reset", am.state == AM_IDLE, "state %s", AM_STATE_NAMES[am.state]);

    /* timing across the 32-bit millisecond wrap */
    am_init(&am, NULL, 1, 0, 0xFFFFA000u); t = 0xFFFFA000u; for (k = 0; k < 5; k++) { aw(&am, c, 1, 1, t); t += 5000; }
    { uint32_t mx, gap; int edges; uint32_t t0 = am.episode_start_ms; as_run(&am, c, t0, t0 + 30000, 10, &mx, &gap, &edges);
      CHECK("pattern_exact_across_ms_wrap", mx == am.cfg.pulse_on_ms && gap >= am.cfg.min_off_ms && edges == 6 && (uint32_t)(t0 + 30000) < t0,
            "max %u gap %u edges %d", mx, gap, edges);
      am_service(&am, &c, t0 + am.cfg.alert_max_active_ms);
      uint32_t cs = am.cooldown_start_ms; am_service(&am, &c, cs + am.cfg.cooldown_ms - 1); int still = am.state == AM_COOLDOWN;
      am_service(&am, &c, cs + am.cfg.cooldown_ms);
      CHECK("cooldown_exact_across_ms_wrap", still && am.state == AM_IDLE, "state %s", AM_STATE_NAMES[am.state]); }
}

/* ================================================================== actuator permission across failure scenarios */
static void test_actuator(void) {
    static sess s;
    /* normal monitoring with stress: the actuator pattern runs only in READY */
    g_rng = 501; ss_ready(&s); ss_stress(&s, 1); ss_run(&s, 90);
    CHECK("normal_monitoring_alert_actuates", s.am.alerts_started >= 1 && s.commanded_steps > 0, "starts %u cmd %ld", s.am.alerts_started, s.commanded_steps);
    CHECK("observed_on_time_bounded", s.max_on_run_ms <= s.am.cfg.max_continuous_on_ms && s.min_gap_ms >= s.am.cfg.min_off_ms,
          "max on %u min gap %u", s.max_on_run_ms, s.min_gap_ms);
    /* defence in depth: "not ready" alone (window valid, calibrated, no loss, not latched; a quality-only state that
       keeps the episode) must still withhold the actuator, independently of the other permission bits */
    {
        static alert_manager a; am_init(&a, NULL, 1, 0, 0);
        am_context c; memset(&c, 0, sizeof c);
        c.state = REL_MONITORING_READY; c.window_valid = 1; c.cal_valid = 1;
        auralis_inference_status w; memset(&w, 0, sizeof w);
        w.inference = AURALIS_INFERENCE_VALID; w.smoothed_alert = 1; w.window_alert = 1;
        uint32_t t = 0; int on = 0;
        for (int k = 0; k < 12 && !on; k++) { t += 5000; am_on_window(&a, &c, &w, t); on = am_service(&a, &c, t); }
        c.state = REL_DEGRADED_SIGNAL;
        int cmd = am_service(&a, &c, t + 10);
        CHECK("not_ready_alone_withholds_actuator", on && !cmd && (a.inhibit & AM_I_NOT_READY) &&
              !(a.inhibit & (AM_I_PERMISSION_MASK & ~(uint32_t)AM_I_NOT_READY)),
              "on %d cmd %d inhibit 0x%x", on, cmd, (unsigned)a.inhibit);
    }
    /* startup: never commanded before the first READY */
    g_rng = 502; ss_init(&s); ss_stress(&s, 1); ss_zero_done(&s); long first_ready = -1, cmd_before = 0;
    for (long i = 0; i < 4 * 400; i++) { ss_step(&s); if (s.rm.state == REL_MONITORING_READY && first_ready < 0) first_ready = i;
        if (first_ready < 0 && s.cmd) cmd_before++; }
    CHECK("startup_never_commanded", cmd_before == 0, "%ld", cmd_before);
    /* calibration rejection: never commanded */
    g_rng = 503; ss_init(&s); s.scr_amp = 0; s.scr_every = 0; s.hr = 112; ss_zero_done(&s); ss_run(&s, 700);
    CHECK("calibration_rejection_never_commanded", s.commanded_steps == 0 && s.rm.cal_rejected >= 1, "cmd %ld", s.commanded_steps);
    /* sensor disconnection during an active alert */
    g_rng = 504; ss_ready(&s); ss_stress(&s, 1); { long guard = 0; while (s.am.state != AM_ACTIVE && guard++ < 4L * 600) ss_step(&s); }
    uint32_t t_inhibit = ss_now(&s) + 250u; ss_ppg_fault(&s, 1); ss_step(&s);
    CHECK("sensor_disconnection_turns_off", s.cmd == 0 && s.am.state == AM_INHIBITED, "cmd %d state %s", s.cmd, AM_STATE_NAMES[s.am.state]);
    long c0 = s.commanded_steps; ss_run(&s, 30);
    CHECK("no_actuation_during_sensor_fault", s.commanded_steps == c0, "cmd %ld -> %ld", c0, s.commanded_steps);
    /* recovery: no reactivation until fresh evidence and the cooldown allow it */
    ss_ppg_fault(&s, 0); { long i, react = -1;
      for (i = 0; i < 4 * 400; i++) { ss_step(&s); if (s.am.state == AM_ACTIVE) { react = i; break; } }
      CHECK("recovery_reactivation_waits_for_cooldown", react >= 0 && ss_now(&s) - t_inhibit >= s.am.cfg.cooldown_ms,
            "reactivated %ld steps, %u ms after the inhibition", react, ss_now(&s) - t_inhibit); }
    /* recalibration while an alert is active */
    g_rng = 505; ss_ready(&s); ss_stress(&s, 1); { long guard = 0; while (s.am.state != AM_ACTIVE && guard++ < 4L * 600) ss_step(&s); }
    rel_cmd_request_recalibration(&s.rm, &s.ip, ss_now(&s)); ss_step(&s);
    CHECK("recalibration_turns_off_active_alert", s.cmd == 0 && s.am.state == AM_INHIBITED && s.rm.state == REL_CALIBRATING, "cmd %d am %s rel %s",
          s.cmd, AM_STATE_NAMES[s.am.state], REL_STATE_NAMES[s.rm.state]);
    c0 = s.commanded_steps; ss_run(&s, 300);
    CHECK("no_actuation_while_recalibrating", s.commanded_steps == c0, "cmd %ld", s.commanded_steps - c0);
    /* dismissal stops the actuator; monitoring and windows continue */
    g_rng = 506; ss_ready(&s); ss_stress(&s, 1); { long guard = 0; while (s.am.state != AM_ACTIVE && guard++ < 4L * 600) ss_step(&s); }
    am_dismiss(&s.am, ss_now(&s)); int nw = s.n_windows; c0 = s.commanded_steps; ss_run(&s, 60);
    CHECK("dismissal_stops_actuator_keeps_monitoring", s.commanded_steps == c0 && s.n_windows >= nw + 12 && s.rm.state == REL_MONITORING_READY,
          "cmd %ld windows %d", s.commanded_steps - c0, s.n_windows - nw);
    /* invalid inference: intermittent quality loss under stress never drives the output on an invalid window */
    g_rng = 507; ss_ready(&s); ss_stress(&s, 1); int viol = 0;
    for (int k = 0; k < 4 * 600; k++) { s.bvp_ok = (k / 20) % 7 != 3; ss_step(&s); if (s.cmd && s.last.inference != AURALIS_INFERENCE_VALID) viol++; }
    CHECK("invalid_inference_never_commanded", viol == 0, "%d", viol);
    /* watchdog / abnormal reset while active: the new boot starts with the actuator off and no alert */
    g_rng = 508; ss_ready(&s); ss_stress(&s, 1); { long guard = 0; while (!s.cmd && guard++ < 4L * 600) ss_step(&s); }
    ss_init_ex(&s, 1, 0, 1, 0); ss_step(&s);
    CHECK("reset_starts_with_actuator_off", s.cmd == 0 && s.am.state == AM_IDLE && s.rm.state == REL_STARTUP, "cmd %d", s.cmd);
    /* no confirmed actuator and diagnostic build: policy runs (simulated), pin never commanded */
    g_rng = 509; ss_init_ex(&s, 0, 0, 0, 1000); ss_stress(&s, 0); ss_zero_done(&s); ss_run(&s, 370); ss_stress(&s, 1); ss_run(&s, 120);
    CHECK("no_actuator_config_never_commanded", s.commanded_steps == 0 && s.policy_steps > 0 && (s.am.inhibit & AM_I_NO_ACTUATOR),
          "cmd %ld policy %ld", s.commanded_steps, s.policy_steps);
    g_rng = 510; ss_init_ex(&s, 1, 1, 0, 1000); ss_zero_done(&s); ss_run(&s, 370); ss_stress(&s, 1); ss_run(&s, 120);
    CHECK("diagnostic_build_never_commanded", s.commanded_steps == 0 && s.policy_steps > 0 && (s.am.inhibit & AM_I_DIAGNOSTIC_BUILD),
          "cmd %ld policy %ld", s.commanded_steps, s.policy_steps);
}

/* ================================================================== integration with the production pipeline */
static void test_integration(void) {
    /* the reliability and alert layers never change a pipeline output: same seed with and without them */
    static sess a; static inference_pipeline ip; static ip_ppg_status ps;
    g_rng = 601; ss_init(&a); ss_zero_done(&a);
    ip_config c; ip_default_config(&c); c.imu_present = 1; ip_init(&ip, &c); ps = a.ps;
    /* replay: run the session, and in parallel feed a bare pipeline with an identical stream (regenerated) */
    unsigned long rng_a = 602, rng_b = 602; long mism = 0, windows = 0;
    long n_bvp = 1 * 16, n_eda = 1;   /* the zero-step step above already advanced the session by one period */
    { /* catch the bare pipeline up with the session's first step using the same generator state */
      g_rng = 601; for (int k = 0; k < 16; k++) { ppg_out_sample o; double t = k / 64.0; o.t_us = (int64_t)k * PPG_FE_GRID_US; o.flags = 0;
          o.value = (float)(300.0 * pulse_shape(t, 66)) + (float)(2.0 * nrand()); ip_push_bvp(&ip, &o); }
      for (int k = 0; k < 8; k++) ip_push_motion(&ip, (float)(1.0 + 0.01 * nrand()));
      eda_sample e; e.raw_us = e.conductance_us = (float)eda_value(0.0, 2.0, 30, 0.05); e.invalid = 0; auralis_inference_status st;
      ip_push_eda(&ip, &e, 250000, &ps, &st); }
    for (long i = 0; i < 4L * 1800; i++) {
        int stress = (i / 4) % 600 >= 450, loss = (i / 4) % 433 < 3 && i > 4 * 600;
        g_rng = rng_a; ss_stress(&a, stress); a.bvp_ok = !loss; ss_step(&a); rng_a = g_rng;
        g_rng = rng_b;
        for (int k = 0; k < 16; k++) { double t = n_bvp / 64.0; int64_t tb = (int64_t)n_bvp * PPG_FE_GRID_US;
            if (!loss) { ppg_out_sample o; o.t_us = tb; o.flags = 0; o.value = (float)(300.0 * pulse_shape(t, stress ? 112 : 66)) + (float)(2.0 * nrand()); ip_push_bvp(&ip, &o); }
            else { ps.last_contact_loss_us = tb; ip_note_ppg_invalid(&ip); }
            n_bvp++; }
        for (int k = 0; k < 8; k++) ip_push_motion(&ip, (float)(1.0 + 0.01 * nrand()));
        eda_sample e; e.raw_us = e.conductance_us = (float)eda_value(n_eda / 4.0, 2.0, stress ? 5 : 30, stress ? 0.15 : 0.05); e.invalid = 0;
        n_eda++; auralis_inference_status st; int got = ip_push_eda(&ip, &e, (int64_t)n_eda * 250000, &ps, &st); rng_b = g_rng;
        if (got != a.got) mism++;
        if (got) { windows++;
            if (st.inference != a.last.inference || st.reasons != a.last.reasons || st.window_alert != a.last.window_alert ||
                st.smoothed_alert != a.last.smoothed_alert || st.alert_state != a.last.alert_state || st.actuator_on != a.last.actuator_on ||
                memcmp(&st.logit, &a.last.logit, sizeof(float)) || memcmp(&st.hr_mean_bpm, &a.last.hr_mean_bpm, sizeof(float)) ||
                memcmp(&st.eda_slope_rel, &a.last.eda_slope_rel, sizeof(float)) || memcmp(&st.scr_count_rel, &a.last.scr_count_rel, sizeof(float)))
                mism++; }
    }
    CHECK("reliability_layer_leaves_pipeline_outputs_bit_identical", mism == 0 && windows > 340 && a.am.alerts_started > 0,
          "mismatches %ld windows %ld alerts %u", mism, windows, a.am.alerts_started);
    CHECK("pipeline_alert_and_policy_are_separate_fields", a.ip.alert_state <= AURALIS_ALERT_SUSPENDED_SIGNAL_LOSS && sizeof(alert_manager) < 512,
          "size %lu", (unsigned long)sizeof(alert_manager));
    printf("INFO reliability_manager_bytes %lu alert_manager_bytes %lu progress_watchdog_bytes %lu\n", (unsigned long)sizeof(reliability_manager),
           (unsigned long)sizeof(alert_manager), (unsigned long)sizeof(progress_watchdog));
}

/* ================================================================== P4 power interlock (sketch sequence) */
/* Mirrors enterPowerHold() / powerService() of auralis_model_d.ino on the production managers: the hold restarts the
   pipeline (calibration discarded), notes the restart and sets the inhibit, then one reliability/alert pass runs.
   While held no EDA frame reaches the pipeline (edaTickStep discards it); release restarts from the zero step. */
static void ss_restart_pipeline(sess *s) { ip_config c; ip_default_config(&c); c.imu_present = 1; ip_init(&s->ip, &c); }
static void ss_pass(sess *s) {
    uint32_t now = ss_now(s); rel_state before = s->rm.state;
    rel_service(&s->rm, &s->ip, &s->ps, s->t_us, now);
    am_context c = am_context_from(&s->rm, &s->ip); s->cmd = am_service(&s->am, &c, now);
    ss_observe(s, before);
}
static void ss_power_hold(sess *s) {
    uint32_t now = ss_now(s);
    ss_restart_pipeline(s); rel_note_pipeline_restart(&s->rm, &s->ip, now); rel_set_power_inhibit(&s->rm, &s->ip, 1, now);
    ss_pass(s);
}
static void ss_hold_step(sess *s) { s->n_bvp += 16; s->n_eda++; s->t_us = (int64_t)s->n_eda * 250000; s->ps.last_discontinuity_us = s->t_us; ss_pass(s); }
static void ss_power_release(sess *s) {
    uint32_t now = ss_now(s);
    rel_set_power_inhibit(&s->rm, &s->ip, 0, now); ss_restart_pipeline(s); rel_note_pipeline_restart(&s->rm, &s->ip, now);
    s->reset_next = 1; ss_zero_done(s);
}

static void test_power_interlock(void) {
    static sess s;
    /* USB insertion during an active alert */
    g_rng = 1201; ss_ready(&s); ss_stress(&s, 1);
    long guard = 0; while (!(s.am.state == AM_ACTIVE && s.cmd) && guard++ < 4L * 600) ss_step(&s);
    CHECK("power: alert commanded before the interlock", s.am.state == AM_ACTIVE && s.cmd, "am %d cmd %d", (int)s.am.state, s.cmd);
    uint32_t inval = s.rm.cal_invalidations;
    ss_power_hold(&s);
    CHECK("power: interlock commands the actuator off in the same pass", s.cmd == 0 && !s.am.commanded_on && !am_actuator_permitted(&s.am),
          "cmd %d inhibit 0x%x", s.cmd, (unsigned)s.am.inhibit);
    CHECK("power: power_interlock inhibit and fault reported", (s.am.inhibit & AM_I_POWER_INTERLOCK) && (rel_faults(&s.rm) & REL_F_POWER_INTERLOCK),
          "inhibit 0x%x faults 0x%x", (unsigned)s.am.inhibit, (unsigned)rel_faults(&s.rm));
    CHECK("power: state startup and calibration discarded", s.rm.state == REL_STARTUP && !rel_calibration_valid(&s.ip) &&
          s.rm.cal_invalidations == inval + 1 && s.rm.last_invalidation == REL_INV_PIPELINE_RESTART,
          "state %d inval %u", (int)s.rm.state, s.rm.cal_invalidations);
    long held_cmd = 0, held_bad = 0;
    for (int i = 0; i < 4 * 120; i++) { ss_hold_step(&s); held_cmd += s.cmd; held_bad += s.rm.state != REL_STARTUP || s.am.state == AM_ACTIVE; }
    CHECK("power: no resumption while held (120 s)", held_cmd == 0 && held_bad == 0, "cmd %ld bad %ld", held_cmd, held_bad);

    /* release: nothing before a new zero step, warm-up and calibration; then fresh valid windows */
    uint32_t acc = s.rm.cal_accepted; ss_stress(&s, 0);
    ss_power_release(&s);
    long first_ready = -1, cmd_before = 0;
    for (long i = 0; i < 4L * 420 && first_ready < 0; i++) { ss_step(&s); if (s.rm.state == REL_MONITORING_READY) first_ready = i; else cmd_before += s.cmd; }
    CHECK("power: release resumes only after recalibration", first_ready >= 4L * 300 && s.rm.cal_accepted == acc + 1 && cmd_before == 0,
          "first ready %.1f s cal %u cmd %ld", first_ready / 4.0, s.rm.cal_accepted, cmd_before);
    CHECK("power: inhibit cleared after release", !(rel_faults(&s.rm) & REL_F_POWER_INTERLOCK) && !s.rm.power_inhibit, "x");

    /* inhibited from boot (the P4 sketch holds before the zero step): even with data flowing and the startup flag
       set (defence in depth), never ready, never commanded */
    g_rng = 1202; ss_init(&s); rel_set_power_inhibit(&s.rm, &s.ip, 1, ss_now(&s)); ss_zero_done(&s); ss_stress(&s, 1);
    long boot_ready = 0, boot_cmd = 0;
    for (int i = 0; i < 4 * 420; i++) { ss_step(&s); boot_ready += s.rm.state == REL_MONITORING_READY; boot_cmd += s.cmd; }
    CHECK("power: inhibited at boot is never ready or commanded", boot_ready == 0 && boot_cmd == 0 && s.rm.state == REL_STARTUP,
          "ready %ld cmd %ld state %d", boot_ready, boot_cmd, (int)s.rm.state);

    /* simultaneous power interlock and sensor fault: both reported; the interlock decides the state; the sensor fault
       remains after the interlock is released */
    g_rng = 1203; ss_ready(&s);
    ss_ppg_fault(&s, 1); ss_run(&s, 1);
    CHECK("power: sensor fault alone", s.rm.state == REL_SENSOR_FAULT, "state %d", (int)s.rm.state);
    ss_power_hold(&s);
    uint32_t f = rel_faults(&s.rm);
    CHECK("power: both faults reported, interlock decides", s.rm.state == REL_STARTUP && (f & REL_F_POWER_INTERLOCK) && (f & REL_F_PPG_SENSOR) && s.cmd == 0,
          "state %d faults 0x%x", (int)s.rm.state, (unsigned)f);
    ss_hold_step(&s); rel_set_power_inhibit(&s.rm, &s.ip, 0, ss_now(&s)); ss_restart_pipeline(&s); rel_note_pipeline_restart(&s.rm, &s.ip, ss_now(&s));
    rel_set_startup_complete(&s.rm, &s.ip, ss_now(&s)); ss_pass(&s);
    CHECK("power: sensor fault remains after release", s.rm.state == REL_SENSOR_FAULT && !(rel_faults(&s.rm) & REL_F_POWER_INTERLOCK), "state %d", (int)s.rm.state);

    /* excitation fault (eda_excitation.h latch) from READY during an alert: SENSOR_FAULT, commanded off */
    g_rng = 1204; ss_ready(&s); ss_stress(&s, 1);
    guard = 0; while (!(s.am.state == AM_ACTIVE && s.cmd) && guard++ < 4L * 600) ss_step(&s);
    rel_set_excitation_fault(&s.rm, &s.ip, 1, ss_now(&s)); ss_pass(&s);
    CHECK("power: excitation fault is a sensor fault and stops the output", s.rm.state == REL_SENSOR_FAULT && (rel_faults(&s.rm) & REL_F_EXCITATION) &&
          s.cmd == 0 && !am_actuator_permitted(&s.am), "state %d cmd %d", (int)s.rm.state, s.cmd);
    long ex_bad = 0; for (int i = 0; i < 4 * 120; i++) { ss_step(&s); ex_bad += s.cmd || s.rm.state == REL_MONITORING_READY; }
    CHECK("power: excitation fault holds (latched until reset)", ex_bad == 0, "%ld", ex_bad);

    /* the interlock alone (every other condition ready) withdraws the actuator permission and is a fault-class end */
    { static alert_manager a; am_init(&a, NULL, 1, 0, 0); am_context c = ctx_ready(); c.power_inhibit = 1;
      am_service(&a, &c, 1000);
      CHECK("power: interlock alone withdraws actuator permission", !am_actuator_permitted(&a) &&
            (a.inhibit & AM_I_PERMISSION_MASK) == AM_I_POWER_INTERLOCK && am_fault_class(&c), "inhibit 0x%x", (unsigned)a.inhibit); }
}

/* ================================================================== invariants under randomized fault injection */
static void test_invariants(void) {
    static sess s; long steps = 0, v_cmd = 0, v_ready = 0, v_active = 0, cmd_steps = 0, ready_steps = 0;
    for (int run = 0; run < 6; run++) {
        g_rng = 700 + (unsigned long)run; ss_init(&s); ss_zero_done(&s);
        unsigned long r = 991 + (unsigned long)run * 7919;
        for (long i = 0; i < 4L * 3600; i++) {
            if (i % 40 == 0) {       /* every 10 s draw one event */
                r = r * 1103515245UL + 12345UL; int ev = (int)((r >> 16) % 40);
                if (ev == 0) s.bvp_ok = 0; else if (ev == 1 || ev == 2) s.bvp_ok = 1;
                if (ev == 3) s.eda_ok = 0; else if (ev == 4 || ev == 5 || ev == 6) s.eda_ok = 1;
                if (ev == 7 && !s.ppg_fault) ss_ppg_fault(&s, 1); else if ((ev == 8 || ev == 9) && s.ppg_fault) ss_ppg_fault(&s, 0);
                if (ev == 10) rel_cmd_request_recalibration(&s.rm, &s.ip, ss_now(&s));
                if (ev == 11) am_dismiss(&s.am, ss_now(&s));
                if (ev >= 12 && ev < 20) ss_stress(&s, 1); else if (ev >= 20 && ev < 26) ss_stress(&s, 0);
                if (ev == 26) { s.ps.last_discontinuity_us = s.t_us; s.reset_next = 1; }
            }
            ss_step(&s); steps++;
            if (s.cmd) { cmd_steps++;
                if (!(s.rm.state == REL_MONITORING_READY && s.rm.window_class == REL_WC_VALID && rel_calibration_valid(&s.ip) && !s.rm.loss_now &&
                      s.am.state == AM_ACTIVE && s.last.inference == AURALIS_INFERENCE_VALID && s.last.smoothed_alert && !s.ppg_fault)) v_cmd++; }
            if (s.rm.state == REL_MONITORING_READY) { ready_steps++;
                if (!(s.last.inference == AURALIS_INFERENCE_VALID && rel_calibration_valid(&s.ip) && s.ip.phase == AURALIS_PHASE_RUNNING &&
                      !s.rm.ppg.fault && !s.rm.eda.fault)) v_ready++; }
            if (s.am.state == AM_ACTIVE) { am_context c = am_context_from(&s.rm, &s.ip); if (am_fault_class(&c)) v_active++; }
        }
        char nm[64]; snprintf(nm, sizeof nm, "inv_no_illegal_transitions_run%d", run);
        CHECK(nm, s.rm.illegal_transitions == 0, "%u", s.rm.illegal_transitions);
    }
    CHECK("inv_commanded_implies_every_safety_condition", v_cmd == 0 && cmd_steps > 100, "violations %ld commanded %ld", v_cmd, cmd_steps);
    CHECK("inv_ready_implies_valid_window_and_calibration", v_ready == 0 && ready_steps > 1000, "violations %ld ready %ld", v_ready, ready_steps);
    CHECK("inv_active_alert_never_fault_class", v_active == 0, "violations %ld", v_active);
    CHECK("inv_observed_on_time_bounded", s.max_on_run_ms <= s.am.cfg.max_continuous_on_ms, "max on %u", s.max_on_run_ms);
    printf("INFO invariant_steps %ld commanded_steps %ld ready_steps %ld\n", steps, cmd_steps, ready_steps);
}

/* ================================================================== device-status fixture (synthetic, AUR1 records) */
static void fx_sink(const char *line, void *ctx) { (void)ctx; printf("%s\n", line); }
static dv_out g_fx; static uint32_t g_fx_seq; static uint32_t g_fx_sig = 0xFFFFFFFFu; static uint32_t g_fx_ep_logged = 0xFFFFFFFFu;
static const dv_wdt_info FX_WDT = { 0, -1, "not_applicable" };
static void fx_emit(sess *s, int force) {
    uint32_t ep = s->am.alerts_started + s->am.alerts_resumed;
    int cmd_first = s->am.commanded_on && ep != g_fx_ep_logged;   /* first energised step of each episode only */
    if (cmd_first) g_fx_ep_logged = ep;
    uint32_t sig = (uint32_t)s->rm.state | ((uint32_t)s->am.state << 4) | (rel_faults(&s->rm) << 8) |
                   ((uint32_t)s->rm.last_cal_outcome << 16) | ((uint32_t)s->rm.last_invalidation << 20);
    if (!force && !cmd_first && sig == g_fx_sig) return;
    g_fx_sig = sig;
    progress_watchdog pw; pw_init(&pw, PW_CP_ACQUISITION, 0);   /* host: no watchdog; the record still carries the fields */
    dv_emit_device_status(&g_fx, &s->rm, &s->ip, &s->am, &pw, &FX_WDT, "host", "synthetic", ss_now(s) - s->ms0, g_fx_seq++,
                          s->got ? (long)s->last.window_index : -1, ss_now(s), NULL);
}
static void fx_run(sess *s, double seconds) { long n = (long)(seconds * 4); for (long i = 0; i < n; i++) { ss_step(s); fx_emit(s, 0); } }

static void run_fixture(void) {
    static sess s; dv_out_init(&g_fx, fx_sink, 0);
    g_rng = 901; ss_init_ex(&s, 1, 0, 0, 0);
    fx_emit(&s, 1);                                             /* boot: startup                                   */
    s.scr_amp = 0; s.scr_every = 0; fx_run(&s, 2); rel_set_startup_complete(&s.rm, &s.ip, ss_now(&s)); fx_emit(&s, 1);
    fx_run(&s, 60 + 300 + 2);                                   /* flat EDA: calibration rejected, retry running   */
    s.scr_amp = 0.05; s.scr_every = 30; fx_run(&s, 620);        /* retry with normal EDA: accepted, ready          */
    ss_stress(&s, 1); fx_run(&s, 75);                           /* alert active, pulses                            */
    s.bvp_ok = 0; fx_run(&s, 8); s.bvp_ok = 1; fx_run(&s, 70);  /* signal loss: inhibited, recovery                */
    for (int i = 0; i < 4 * 600 && s.am.state != AM_ACTIVE; i++) { ss_step(&s); fx_emit(&s, 0); }   /* cooldown ends, alert returns */
    fx_run(&s, 10);
    am_dismiss(&s.am, ss_now(&s)); fx_emit(&s, 1);              /* user dismissal while active                    */
    fx_run(&s, 60);
    ss_stress(&s, 0); fx_run(&s, 30);
    ss_ppg_fault(&s, 1); fx_run(&s, 10); ss_ppg_fault(&s, 0); fx_run(&s, 60);   /* sensor fault and recovery      */
    s.eda_ok = 0; fx_run(&s, 61); s.eda_ok = 1; fx_run(&s, 20);  /* prolonged EDA loss: calibration invalidated     */
    rel_cmd_request_recalibration(&s.rm, &s.ip, ss_now(&s)); fx_emit(&s, 1);
}

/* Retired as-designed P4 records from a live session (power interlock, excitation fault) with the hardware object
   filled the way the firmware 0.6.0 sketch did for a wiring-confirmed board with power sensing, a battery divider and
   the motor (host: "normal" build). No current firmware reports this board; the records keep the validator's
   battery-measuring rules exercised so that earlier logs stay valid. */
static void fx_emit_p4(sess *s, const char *excitation, const char *exc_fault, uint32_t interlock_raw, uint32_t epoch, const char *usb) {
    dv_hw_status hw; memset(&hw, 0, sizeof hw);
    hw.board = "xiao_esp32c3_p4"; hw.hw_revision = "perfboard_p4"; hw.pin_profile = "perfboard_p4_wiring_confirmed"; hw.pins_confirmed = 1;
    hw.perm_eda_excitation = 1; hw.perm_power_sense = 1; hw.perm_status_led = 1; hw.perm_motor = 1;
    hw.eda_topology = "switched"; hw.excitation_state = excitation; hw.excitation_fault = exc_fault;
    hw.excitation_selects = 2; hw.wrist_last_valid = !strcmp(excitation, "wrist"); hw.finger_status = "not_permitted";
    hw.power_sensed = 1; hw.usb = usb; hw.battery_mv = 3900; hw.battery_state = "ok";
    hw.interlock_active = s->rm.power_inhibit; hw.interlock_raw = interlock_raw; hw.interlock_epoch = epoch;
    hw.actuator_backend = "pwm"; hw.actuator_configured = 1; hw.actuator_fault = "none";
    int fault = (rel_faults(&s->rm) & (REL_F_PPG_SENSOR | REL_F_EDA_SENSOR | REL_F_LATCHED | REL_F_EXCITATION)) != 0;
    hw.led_pattern = SI_PATTERN_NAMES[si_select(s->rm.power_inhibit, fault, (int)s->rm.state)]; hw.button_events = 0;
    progress_watchdog pw; pw_init(&pw, PW_CP_ACQUISITION, 0);
    dv_emit_device_status(&g_fx, &s->rm, &s->ip, &s->am, &pw, &FX_WDT, "normal", "synthetic", ss_now(s) - s->ms0, g_fx_seq++,
                          s->got ? (long)s->last.window_index : -1, ss_now(s), &hw);
}
static void run_status_p4(void) {
    static sess s; dv_out_init(&g_fx, fx_sink, 0); g_fx_seq = 0;
    g_rng = 1301; ss_ready(&s); ss_stress(&s, 1);
    for (int i = 0; i < 4 * 600 && !(s.am.state == AM_ACTIVE && s.cmd); i++) ss_step(&s);
    fx_emit_p4(&s, "wrist", "none", 0, 0, "absent");                               /* ready, alert commanded    */
    ss_power_hold(&s); fx_emit_p4(&s, "idle", "none", PS_R_USB_PRESENT, 1, "present");   /* USB inserted        */
    for (int i = 0; i < 40; i++) ss_hold_step(&s);
    fx_emit_p4(&s, "idle", "none", PS_R_USB_SETTLING, 1, "absent");                /* removed, still settling   */
    ss_stress(&s, 0); ss_power_release(&s); fx_emit_p4(&s, "wrist", "none", 0, 1, "absent");   /* zero step again */
    ss_run(&s, 60 + 300 + 10); fx_emit_p4(&s, "wrist", "none", 0, 1, "absent");    /* recalibrated, ready       */
    rel_set_excitation_fault(&s.rm, &s.ip, 1, ss_now(&s)); ss_pass(&s);
    fx_emit_p4(&s, "idle", "readback_mismatch", 0, 1, "absent");                   /* excitation fault          */
}

/* As-built P4 records (firmware hand-over, 14 Dec 2026): USB detection, excitation, LED and motor confirmed (compile-only
   values) but NO battery divider, so the hardware object reports battery_state "not_fitted", battery_mv null and the
   battery_not_fitted interlock reason in every record, and the interlock is never released (host: "normal" build). */
static void fx_emit_p4_as_built(sess *s, const char *exc_fault, uint32_t interlock_raw, uint32_t epoch, const char *usb) {
    dv_hw_status hw; memset(&hw, 0, sizeof hw);
    hw.board = "xiao_esp32c3_p4_as_built"; hw.hw_revision = "perfboard_p4_as_built";
    hw.pin_profile = "perfboard_p4_as_built_wiring_confirmed"; hw.pins_confirmed = 1;
    hw.perm_eda_excitation = 1; hw.perm_power_sense = 1; hw.perm_status_led = 1; hw.perm_motor = 1;
    hw.eda_topology = "switched"; hw.excitation_state = "idle"; hw.excitation_fault = exc_fault;
    hw.excitation_selects = 0; hw.wrist_last_valid = 0; hw.finger_status = "not_permitted";
    hw.power_sensed = 1; hw.usb = usb; hw.battery_mv = -1; hw.battery_state = "not_fitted";
    hw.interlock_active = s->rm.power_inhibit; hw.interlock_raw = interlock_raw | PS_R_BATTERY_NOT_FITTED; hw.interlock_epoch = epoch;
    hw.actuator_backend = "pwm"; hw.actuator_configured = 1; hw.actuator_fault = "none";
    int fault = (rel_faults(&s->rm) & (REL_F_PPG_SENSOR | REL_F_EDA_SENSOR | REL_F_LATCHED | REL_F_EXCITATION)) != 0;
    hw.led_pattern = SI_PATTERN_NAMES[si_select(s->rm.power_inhibit, fault, (int)s->rm.state)]; hw.button_events = 0;
    progress_watchdog pw; pw_init(&pw, PW_CP_ACQUISITION, 0);
    dv_emit_device_status(&g_fx, &s->rm, &s->ip, &s->am, &pw, &FX_WDT, "normal", "synthetic", ss_now(s) - s->ms0, g_fx_seq++,
                          s->got ? (long)s->last.window_index : -1, ss_now(s), &hw);
}
static void run_status_p4_as_built(void) {
    static sess s; dv_out_init(&g_fx, fx_sink, 0); g_fx_seq = 0;
    g_rng = 1307; ss_init(&s); ss_power_hold(&s);                                   /* startup: held, as the sketch */
    fx_emit_p4_as_built(&s, "none", PS_R_USB_UNKNOWN, 0, "unknown");                 /* boot, USB not yet read     */
    for (int i = 0; i < 40; i++) ss_hold_step(&s);
    fx_emit_p4_as_built(&s, "none", PS_R_USB_PRESENT, 0, "present");                 /* USB connected              */
    for (int i = 0; i < 40; i++) ss_hold_step(&s);
    fx_emit_p4_as_built(&s, "none", PS_R_USB_SETTLING, 0, "absent");                 /* USB removed, settling      */
    for (int i = 0; i < 400; i++) ss_hold_step(&s);
    fx_emit_p4_as_built(&s, "none", 0, 0, "absent");                                 /* battery only: still held   */
    rel_set_excitation_fault(&s.rm, &s.ip, 1, ss_now(&s)); ss_pass(&s);
    fx_emit_p4_as_built(&s, "readback_mismatch", 0, 0, "absent");                    /* excitation fault, held     */
}

static void run_status_max(void) {
    static reliability_manager rm; static inference_pipeline ip; static alert_manager am; static progress_watchdog pw;
    ip_config c; ip_default_config(&c); ip_init(&ip, &c); ip.phase = AURALIS_PHASE_CALIBRATING; ip.fe.calibrating = 1;
    memset(&rm, 0xFF, sizeof rm); rm.state = REL_CALIBRATION_REJECTED; rm.last_cal_outcome = REL_CAL_OUTCOME_INTERRUPTED;
    rm.last_invalidation = REL_INV_PROLONGED_EDA_LOSS;   /* longest names everywhere */ rm.reset_class = REL_RESET_ABNORMAL; rm.state_since_ms = 0;
    rm.ppg.awaiting_data = 0; rm.eda.needs_attention = 1;
    memset(&am, 0xFF, sizeof am); am.state = AM_COOLDOWN; am.inhibit = (1u << AM_I_COUNT) - 1u; am.cooldown_start_ms = 0;
    am.cfg.cooldown_ms = 0xFFFFFFFFu;
    memset(&pw, 0xFF, sizeof pw);
    dv_wdt_info wd = { 1, 2147483647L, "interrupt_wdt" };
    dv_out_init(&g_fx, fx_sink, 0);
    /* hardware object with the longest names, every interlock bit and maximal counters */
    dv_hw_status hw = { "xiao_esp32c3_p4_as_built", "perfboard_p4_as_built", "perfboard_p4_as_built_wiring_confirmed", 1, 1, 1, 1, 1, 1, 1,
                        "fixed_divider", "not_present", "readback_mismatch", 0xFFFFFFFFu, 0xFFFFFFFFu, 1,
                        "disabled_acquisition_budget", 1, "not_sensed", 2147483647L, "recovering", 1,
                        (1u << PS_R_COUNT) - 1u, 0xFFFFFFFFu, "none", 1, "timer_create", 0xFFFFFFFFu, 0xFFFFFFFFu,
                        "power_inhibit", 2147483647L, 1 };
    dv_emit_device_status(&g_fx, &rm, &ip, &am, &pw, &wd, "diagnostic", "synthetic", 0xFFFFFFFFu, 0xFFFFFFFFu, 2147483647L, 1u, &hw);
}

/* ------------------------------------------------------------------ actuator output: off-timer fail-safe
   (actuator_output.h, the production path of the sketch) with a fake timer and pin */
static struct {
    int level, highs, armed, locked, high_unsafe, starts, stops;
    int start_rc, stop_rc, fire_in_start;
    int64_t now, expiry;
    actuator_output *ao;
} T;
static void t_low(void) { T.level = 0; }
static void t_high(void) { T.level = 1; T.highs++; if (!T.armed || !T.locked) T.high_unsafe++; }
static int t_start(uint64_t us) {
    T.starts++;
    if (T.start_rc) return T.start_rc;
    if (T.armed) return AO_ERR_NOT_RUNNING;
    T.armed = 1; T.expiry = T.now + (int64_t)us;
    if (T.fire_in_start) { T.now = T.expiry; T.armed = 0; ao_timer_expired(T.ao); }
    return 0;
}
static int t_stop(void) {
    T.stops++;
    if (T.stop_rc) return T.stop_rc;
    if (!T.armed) return AO_ERR_NOT_RUNNING;
    T.armed = 0; return 0;
}
static int64_t t_now(void) { return T.now; }
static void t_lock(void) { T.locked++; }
static void t_unlock(void) { T.locked--; }
static const ao_hal T_HAL = { t_low, t_high, t_start, t_stop, t_now, t_lock, t_unlock };
static void t_boot(actuator_output *ao, int create_rc) {
    memset(&T, 0, sizeof T); T.now = 1000; T.ao = ao; T.level = 1;      /* init must drive the pin LOW */
    ao_init(ao, &T_HAL, create_rc);
}
static void t_expire(void) { T.now = T.expiry; T.armed = 0; ao_timer_expired(T.ao); }
static int t_latched(actuator_output *ao) {
    int highs = T.highs; T.start_rc = T.stop_rc = 0;
    for (int k = 0; k < 4; k++) { ao_set(ao, 0, 2000000u); T.now += 10000000; ao_set(ao, 1, 2000000u); }
    return T.level == 0 && T.highs == highs;
}

static void test_timer(void) {
    static actuator_output ao;
    const uint64_t cap = 2000000u;
    { actuator_output z; memset(&z, 0, sizeof z); memset(&T, 0, sizeof T); ao_set(&z, 1, cap); ao_timer_expired(&z);
      CHECK("timer: uninitialised output never energises", T.highs == 0 && T.starts == 0, "highs %d", T.highs); }
    t_boot(&ao, 0);
    CHECK("timer: init drives LOW without fault", T.level == 0 && ao.fault == AO_FAULT_NONE, "level %d", T.level);
    ao_set(&ao, 1, cap);
    CHECK("timer: HIGH only with the cap armed, under the lock", T.level == 1 && T.expiry == T.now + (int64_t)cap &&
          !T.high_unsafe && !T.locked, "unsafe %d", T.high_unsafe);
    T.now += 1000000; ao_set(&ao, 0, cap);
    CHECK("timer: off drives LOW and stops", T.level == 0 && !T.armed && ao.fault == AO_FAULT_NONE, "level %d", T.level);

    t_boot(&ao, 0x101); ao_set(&ao, 1, cap);
    CHECK("timer: creation failure never energises", T.highs == 0 && T.starts == 0 && ao.fault == AO_FAULT_TIMER_CREATE &&
          ao.fault_rc == 0x101, "fault %d", (int)ao.fault);
    CHECK("timer: creation failure latched", t_latched(&ao), "highs %d", T.highs);

    t_boot(&ao, 0); T.start_rc = 0x103; ao_set(&ao, 1, cap);
    CHECK("timer: arm failure never energises", T.level == 0 && T.highs == 0 && ao.fault == AO_FAULT_TIMER_START,
          "level %d fault %d", T.level, (int)ao.fault);
    CHECK("timer: arm failure latched", t_latched(&ao), "highs %d", T.highs);

    t_boot(&ao, 0); ao_set(&ao, 1, cap); T.stop_rc = 0x102; T.now += 1000000; ao_set(&ao, 0, cap);
    CHECK("timer: stop error is a fault, pin LOW", T.level == 0 && ao.fault == AO_FAULT_TIMER_STOP, "fault %d", (int)ao.fault);
    CHECK("timer: stop error latched", t_latched(&ao), "highs %d", T.highs);

    t_boot(&ao, 0); ao_set(&ao, 1, cap); T.armed = 0; T.now += (int64_t)cap - 1; ao_set(&ao, 0, cap);
    CHECK("timer: not running before its deadline is a fault", T.level == 0 && ao.fault == AO_FAULT_TIMER_STOP,
          "fault %d", (int)ao.fault);
    t_boot(&ao, 0); ao_set(&ao, 1, cap); T.armed = 0; T.now += (int64_t)cap; ao_set(&ao, 0, cap);
    CHECK("timer: not running at its deadline is the expiry race", T.level == 0 && ao.fault == AO_FAULT_NONE,
          "fault %d", (int)ao.fault);
    ao_timer_expired(&ao); ao_set(&ao, 1, cap);
    CHECK("timer: callback after off does not latch", T.level == 1 && ao.cap_trips == 0 && ao.stale_callbacks == 1,
          "trips %u stale %u", ao.cap_trips, ao.stale_callbacks);

    t_boot(&ao, 0); ao_set(&ao, 1, cap); T.now += 1000000; ao_set(&ao, 0, cap); T.now += 4000000; ao_set(&ao, 1, cap);
    T.now = T.expiry - 1; ao_timer_expired(&ao);
    CHECK("timer: stale callback leaves the new activation", T.level == 1 && T.armed && ao.cap_trips == 0, "level %d", T.level);
    t_expire();
    CHECK("timer: own expiry forces LOW", T.level == 0 && ao.cap_trips == 1, "level %d", T.level);
    T.now += 10000000; ao_set(&ao, 1, cap);
    CHECK("timer: no re-arm after a trip without off", T.level == 0 && T.starts == 2, "starts %d", T.starts);
    ao_set(&ao, 0, cap); ao_set(&ao, 1, cap);
    CHECK("timer: off then on re-arms after a trip", T.level == 1 && T.starts == 3 && ao.fault == AO_FAULT_NONE, "starts %d", T.starts);
    T.now += 100; ao_set(&ao, 1, cap);
    CHECK("timer: repeated on never extends the cap", T.starts == 3, "starts %d", T.starts);

    t_boot(&ao, 0); T.fire_in_start = 1; ao_set(&ao, 1, cap);
    CHECK("timer: expiry while arming never energises", T.level == 0 && T.highs == 0, "level %d highs %d", T.level, T.highs);

    /* the alert manager loses its actuator permission with the timer */
    {
        static alert_manager a; am_init(&a, NULL, 1, 0, 0);
        am_context c; memset(&c, 0, sizeof c);
        c.state = REL_MONITORING_READY; c.window_valid = 1; c.cal_valid = 1;
        auralis_inference_status w; memset(&w, 0, sizeof w);
        w.inference = AURALIS_INFERENCE_VALID; w.smoothed_alert = 1; w.window_alert = 1;
        t_boot(&ao, 0); T.start_rc = 0x103;
        uint32_t ms = 0; int on = 0;
        for (int k = 0; k < 12 && !on; k++) { ms += 5000; am_on_window(&a, &c, &w, ms); on = am_service(&a, &c, ms); }
        ao_set(&ao, on, cap);
        CHECK("timer: fault is taken once", ao_take_fault(&ao, &a) == 1 && ao_take_fault(&ao, &a) == 0, "fault %d", (int)ao.fault);
        CHECK("timer: fault withdraws the command at once", !a.commanded_on && !am_actuator_permitted(&a) &&
              (a.inhibit & AM_I_NO_ACTUATOR), "inhibit 0x%x", (unsigned)a.inhibit);
        int again = 0;
        for (int k = 0; k < 200; k++) { ms += 250; again |= am_service(&a, &c, ms); }
        CHECK("timer: no automatic reactivation", on && !again && T.highs == 0, "again %d", again);
        CHECK("timer: episode, dismissal and cool-down unaffected", a.state == AM_ACTIVE && am_dismiss(&a, ms) == 1 &&
              a.state == AM_DISMISSED, "state %s", AM_STATE_NAMES[a.state]);
    }

    /* randomised commands, time, expiries, stale callbacks and timer errors */
    {
        unsigned long steps = 0, highs = 0, faults = 0; int bad_cap = 0, bad_fault = 0, bad_unsafe = 0;
        g_rng = 909;
        for (int run = 0; run < 400; run++) {
            t_boot(&ao, urand() < 0.02 ? 0x101 : 0);
            int64_t high_since = -1;
            for (int k = 0; k < 400; k++, steps++) {
                double u = urand();
                T.start_rc = urand() < 0.004 ? 0x103 : 0;
                T.stop_rc = urand() < 0.004 ? 0x102 : 0;
                T.fire_in_start = urand() < 0.01;
                if (u < 0.40) ao_set(&ao, 1, cap);
                else if (u < 0.55) ao_set(&ao, 0, cap);
                else if (u < 0.60) ao_timer_expired(&ao);                    /* spurious / stale callback */
                else T.now += (int64_t)(urand() * 700000.0);
                if (T.armed && T.now >= T.expiry) t_expire();                /* the timer fires when due */
                if (!T.level) high_since = -1; else if (high_since < 0) high_since = T.now;
                if (T.level && T.now - high_since >= (int64_t)cap) bad_cap++;
                if (T.level && ao.fault != AO_FAULT_NONE) bad_fault++;
            }
            highs += (unsigned long)T.highs; faults += ao.fault != AO_FAULT_NONE; bad_unsafe += T.high_unsafe;
        }
        CHECK("timer: random - never HIGH for the cap or longer", bad_cap == 0, "%d", bad_cap);
        CHECK("timer: random - never HIGH after a fault", bad_fault == 0, "%d", bad_fault);
        CHECK("timer: random - never HIGH without an armed timer and the lock", bad_unsafe == 0, "%d", bad_unsafe);
        CHECK("timer: random - exercised", highs > 1000 && faults > 100, "highs %lu faults %lu steps %lu", highs, faults, steps);
    }
}

int main(int argc, char **argv) {
    const char *g = argc > 1 ? argv[1] : "all";
    if (!strcmp(g, "fixture")) { run_fixture(); return 0; }
    if (!strcmp(g, "status-max")) { run_status_max(); return 0; }
    if (!strcmp(g, "status-p4")) { run_status_p4(); return 0; }
    if (!strcmp(g, "status-p4-as-built")) { run_status_p4_as_built(); return 0; }
    int all = !strcmp(g, "all");
    if (all || !strcmp(g, "state"))       test_state();
    if (all || !strcmp(g, "calibration")) test_calibration();
    if (all || !strcmp(g, "sensors"))     test_sensors();
    if (all || !strcmp(g, "watchdog"))    test_watchdog();
    if (all || !strcmp(g, "alerts"))      test_alerts();
    if (all || !strcmp(g, "actuator"))    test_actuator();
    if (all || !strcmp(g, "timer"))       test_timer();
    if (all || !strcmp(g, "integration")) test_integration();
    if (all || !strcmp(g, "invariants"))  test_invariants();
    if (all || !strcmp(g, "flat-ppg"))    test_flat_ppg();
    if (all || !strcmp(g, "integrity"))   test_integrity();
    if (all || !strcmp(g, "power-interlock")) test_power_interlock();
    printf("SUMMARY group=%s passed=%d failed=%d\n", g, g_pass, g_fail);
    return g_fail > 100 ? 100 : g_fail;
}
