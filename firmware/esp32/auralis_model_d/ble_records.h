/*
 * ble_records.h - message bodies of the BLE protocol (ble_protocol.h) built from the firmware's EXISTING records.
 * Plain C99 (also C++), host-tested.
 *
 * Nothing here measures, filters, classifies or decides: every field is copied (or re-coded as an index into the
 * schema's own name table) from the authoritative state that the serial telemetry and device-status records use:
 *   INFERENCE      <- auralis_inference_status (telemetry v1 semantics: null score / decision unless VALID)
 *   DEVICE_STATUS  <- reliability_manager, inference_pipeline, alert_manager, progress_watchdog, watchdog / reset
 *                     info and the hardware object (device_status v1 semantics, see device_verification.h)
 *   EVENT          <- transitions of those records, detected by comparing snapshots (blr_watch)
 * The canonical JSON mapping of every field is in documentation/system-architecture/ble-communication-protocol.md;
 * the host tests compare the decoded BLE records with the serial JSON records produced from the same state.
 */
#ifndef AURALIS_BLE_RECORDS_H
#define AURALIS_BLE_RECORDS_H

#include <stdint.h>
#include <string.h>
#include <math.h>
#include "ble_protocol.h"
#include "inference_status.h"
#include "reliability_manager.h"
#include "alert_manager.h"
#include "progress_watchdog.h"

/* ---- INFERENCE (118 bytes) ---- */
static inline uint8_t blr__tri(int valid, uint8_t v) { return valid ? (uint8_t)(v ? 1 : 0) : 0xFFu; }

static inline uint16_t blr_inference_body(uint8_t *out, uint16_t cap, const auralis_inference_status *st, uint32_t tm_seq) {
    int valid = st->inference == AURALIS_INFERENCE_VALID;
    blp_wr w; blp_wr_init(&w, out, cap);
    blp_u32(&w, tm_seq);
    blp_u32(&w, st->window_index);
    blp_u32(&w, (uint32_t)(st->window_end_us / 1000));          /* window end, ms on the device's EDA clock     */
    blp_u8(&w, (uint32_t)st->phase & 3u); blp_u8(&w, (uint32_t)st->cal_state & 3u);
    blp_u8(&w, (uint32_t)st->inference % 3u); blp_u8(&w, (uint32_t)st->alert_state % 3u);
    blp_u32(&w, st->cal_result); blp_u32(&w, st->reasons);
    blp_f32(&w, valid ? st->logit : NAN);                          /* telemetry v1: null unless VALID           */
    blp_f32(&w, st->logit_threshold);
    blp_f32(&w, st->hr_mean_bpm); blp_f32(&w, st->eda_slope_rel); blp_f32(&w, st->scr_count_rel);
    blp_f32(&w, st->ppg_quality);
    blp_i16(&w, (isfinite(st->hr_mean_bpm) || st->n_beats > 0) ? st->n_beats : -1);   /* telemetry v1 rule       */
    blp_u8(&w, blr__tri(valid, st->window_alert)); blp_u8(&w, blr__tri(valid, st->smoothed_alert));
    blp_u8(&w, st->actuator_on ? 1u : 0u); blp_u8(&w, 0);
    blp_f32(&w, st->ppg_rate_hz > 0.0f ? st->ppg_rate_hz : NAN);
    blp_f32(&w, st->eda_mean_us); blp_f32(&w, st->eda_range_us); blp_f32(&w, st->motion_sd_g);
    const auralis_diagnostics *d = &st->diag;
    blp_u32(&w, (uint32_t)d->windows_total); blp_u32(&w, (uint32_t)d->windows_valid);
    blp_u32(&w, (uint32_t)d->windows_withheld); blp_u32(&w, (uint32_t)d->windows_not_ready);
    blp_u32(&w, (uint32_t)d->alerts_raised); blp_u32(&w, (uint32_t)d->ppg_invalid_samples);
    blp_u32(&w, (uint32_t)d->eda_invalid_samples); blp_u32(&w, (uint32_t)d->bvp_filter_resets);
    blp_u32(&w, (uint32_t)d->eda_filter_resets); blp_u32(&w, (uint32_t)d->cal_attempts);
    blp_u32(&w, (uint32_t)d->cal_rejections); blp_u32(&w, (uint32_t)d->cal_interruptions);
    return w.overflow ? 0 : w.n;
}

/* ---- DEVICE_STATUS (234..274 bytes) ---- */
/* Hardware object: same fields and the same string values as the serial device-status record (dv_hw_status in
   device_verification.h), filled by the sketch from the same expressions. Values describe what the firmware
   configured and commanded; battery_mv is the only measurement (uncalibrated ADC estimate; null when unknown, not
   sensed or not fitted - never a substitute value). */
typedef struct {
    const char *board, *hw_revision, *pin_profile;
    uint8_t pins_confirmed;
    uint8_t perm_eda_excitation, perm_finger_eda, perm_power_sense, perm_status_led, perm_motor, bench_only;
    const char *eda_topology, *excitation_state, *excitation_fault;
    uint32_t excitation_selects, excitation_discarded;
    uint8_t wrist_last_valid;
    const char *finger_status;
    uint8_t power_sensed;
    const char *usb;
    long battery_mv;                  /* -1 = null */
    const char *battery_state;
    uint8_t interlock_active; uint32_t interlock_raw, interlock_epoch;
    const char *actuator_backend;
    uint8_t actuator_configured;
    const char *actuator_fault;
    uint32_t cap_trips, stale_callbacks;
    const char *led_pattern;
    long button_events;               /* -1 = null */
    uint8_t button_stuck;
} blr_hw_status;

typedef struct {
    int subscribed;                   /* task-watchdog user added                       */
    long timeout_s;                   /* -1 = unknown                                   */
    const char *reset_reason;         /* BLP_RESET_REASON_NAMES entry                    */
} blr_wdt_info;

/* skin temperature (NTC, uncalibrated B value: diagnostic only, never a model input) and ADS1115 reference */
typedef struct { float skin_temp_c; float supply_v; } blr_diag_meas;

static inline uint8_t blr__sensor_status(const rel_sensor_health *h) {
    const char *s = h->needs_attention ? "needs_attention" : (h->fault && h->awaiting_data) ? "recovering"
                  : (h->fault && !h->present) ? "not_present" : h->fault ? "fault" : "ok";      /* = dv__sensor */
    return blp_code(BLP_SENSOR_STATUS_NAMES, 5, s);
}
static inline void blr__sensor(blp_wr *w, const rel_sensor_health *h) {
    blp_u32(w, h->attempts); blp_u32(w, h->recoveries); blp_u32(w, h->faults); blp_u32(w, h->comm_errors);
}
static inline int32_t blr__permille(float p) { return isfinite(p) ? (int32_t)(p * 1000.0f + 0.5f) : -1; }   /* = dv__permille */

static inline uint16_t blr_status_body(uint8_t *out, uint16_t cap, const reliability_manager *rm, const inference_pipeline *ip,
                                       const alert_manager *am, const progress_watchdog *pw, const blr_wdt_info *wd,
                                       long window_index, uint32_t now_ms, const blr_diag_meas *dm, const blr_hw_status *hw) {
    blp_wr w; blp_wr_init(&w, out, cap);
    uint32_t f = rel_faults(rm);
    /* reliability */
    blp_u8(&w, (uint32_t)rm->state); blp_u8(&w, rel_inference_eligible(rm) ? 1u : 0u); blp_u16(&w, f);
    blp_u32(&w, (uint32_t)(now_ms - rm->state_since_ms)); blp_u32(&w, rm->transitions); blp_u32(&w, rm->illegal_transitions);
    /* calibration */
    blp_u8(&w, rel_calibration_valid(ip) ? 1u : 0u); blp_u8(&w, (uint32_t)rm->last_cal_outcome & 3u);
    blp_u8(&w, (uint32_t)rm->last_invalidation % REL_INV_COUNT); blp_u8(&w, 0);
    blp_i16(&w, blr__permille(ip_calibration_progress(ip))); blp_i16(&w, blr__permille(ip_warmup_progress(ip)));
    blp_u32(&w, rm->last_rejection_flags);
    blp_u32(&w, rm->cal_accepted); blp_u32(&w, rm->cal_rejected); blp_u32(&w, rm->cal_interrupted);
    blp_u32(&w, rm->cal_invalidations); blp_u32(&w, rm->recal_requests);
    /* sensors */
    blp_u8(&w, blr__sensor_status(&rm->ppg)); blp_u8(&w, blr__sensor_status(&rm->eda));
    blp_u8(&w, rm->imu_present ? 0u : 1u); blp_u8(&w, 0);           /* 0 present_unvalidated, 1 not_present */
    blr__sensor(&w, &rm->ppg); blr__sensor(&w, &rm->eda); blp_u32(&w, rm->imu_read_errors);
    /* alert manager */
    blp_u8(&w, (uint32_t)am->state % AM_STATE_COUNT); blp_u8(&w, am_actuator_permitted(am) ? 1u : 0u);
    blp_u8(&w, am->policy_on ? 1u : 0u); blp_u8(&w, am->commanded_on ? 1u : 0u);
    blp_u16(&w, am->inhibit); blp_u8(&w, am->fresh_valid); blp_u8(&w, 0);
    blp_u32(&w, am->state == AM_COOLDOWN ? am_cooldown_remaining(am, now_ms) : 0xFFFFFFFFu);
    blp_u32(&w, am->alerts_started); blp_u32(&w, am->alerts_ended); blp_u32(&w, am->dismissals);
    blp_u32(&w, am->rate_limited); blp_u32(&w, am->budget_exhausted); blp_u32(&w, am->fault_inhibitions);
    blp_u32(&w, am->activations); blp_u32(&w, am->max_on_trips);
    /* watchdog */
    blp_u8(&w, wd->subscribed ? 1u : 0u); blp_u8(&w, 0); blp_i16(&w, wd->timeout_s >= 0 ? (int32_t)wd->timeout_s : -1);
    blp_u32(&w, pw->stale_ms); blp_u32(&w, pw->feeds); blp_u32(&w, pw->withheld); blp_u32(&w, pw->stall_events);
    blp_u32(&w, pw->max_gap_ms[PW_CP_PPG_SERVICE]); blp_u32(&w, pw->max_gap_ms[PW_CP_EDA_TICK]);
    /* reset */
    blp_u8(&w, blp_code(BLP_RESET_REASON_NAMES, 17, wd->reset_reason)); blp_u8(&w, (uint32_t)rm->reset_class % 3u);
    blp_u8(&w, rm->latched ? 1u : 0u); blp_u8(&w, 0); blp_u32(&w, rm->consecutive_abnormal_resets);
    blp_i32(&w, window_index >= 0 ? (int32_t)window_index : -1);
    /* diagnostic measurements (not in device_status v1; reported separately by the decoder) */
    blp_f32(&w, dm->skin_temp_c); blp_u8(&w, isfinite(dm->skin_temp_c) ? 1u : 0u); blp_u8(&w, 0); blp_u16(&w, 0);
    blp_f32(&w, dm->supply_v);
    /* hardware object */
    blp_u8(&w, blp_code(BLP_BOARD_NAMES, BLP_BOARD_CODES, hw->board)); blp_u8(&w, blp_code(BLP_HW_REVISION_NAMES, BLP_BOARD_CODES, hw->hw_revision));
    blp_u8(&w, hw->pins_confirmed ? 1u : 0u);
    blp_u8(&w, (uint32_t)((hw->perm_eda_excitation ? 1u : 0u) | (hw->perm_finger_eda ? 2u : 0u) | (hw->perm_power_sense ? 4u : 0u) |
                          (hw->perm_status_led ? 8u : 0u) | (hw->perm_motor ? 16u : 0u) | (hw->bench_only ? 32u : 0u)));
    blp_u8(&w, blp_code(BLP_TOPOLOGY_NAMES, 2, hw->eda_topology)); blp_u8(&w, blp_code(BLP_EXCITATION_NAMES, 4, hw->excitation_state));
    blp_u8(&w, blp_code(BLP_EXC_FAULT_NAMES, 4, hw->excitation_fault)); blp_u8(&w, hw->wrist_last_valid ? 1u : 0u);
    blp_u8(&w, blp_code(BLP_FINGER_NAMES, 3, hw->finger_status)); blp_u8(&w, hw->power_sensed ? 1u : 0u);
    blp_u8(&w, blp_code(BLP_USB_NAMES, 4, hw->usb)); blp_u8(&w, blp_code(BLP_BATTERY_NAMES, BLP_BATTERY_CODES, hw->battery_state));
    blp_u8(&w, hw->interlock_active ? 1u : 0u); blp_u8(&w, 0); blp_u16(&w, hw->interlock_raw);
    blp_u16(&w, (hw->battery_mv >= 0 && hw->battery_mv < 0xFFFF) ? (uint32_t)hw->battery_mv : 0xFFFFu); blp_u16(&w, 0);
    blp_u32(&w, hw->interlock_epoch); blp_u32(&w, hw->excitation_selects); blp_u32(&w, hw->excitation_discarded);
    blp_u8(&w, blp_code(BLP_BACKEND_NAMES, 3, hw->actuator_backend)); blp_u8(&w, hw->actuator_configured ? 1u : 0u);
    blp_u8(&w, blp_code(BLP_ACT_FAULT_NAMES, 5, hw->actuator_fault)); blp_u8(&w, blp_code(BLP_LED_NAMES, 8, hw->led_pattern));
    blp_u32(&w, hw->cap_trips); blp_u32(&w, hw->stale_callbacks);
    blp_i32(&w, hw->button_events >= 0 ? (int32_t)hw->button_events : -1); blp_u8(&w, hw->button_stuck ? 1u : 0u);
    blp_str(&w, hw->pin_profile, 40);
    return w.overflow ? 0 : w.n;
}

/* ---- DEVICE_INFO (45..140 bytes) ---- */
typedef struct {
    uint8_t diagnostic_build, security_level;
    uint32_t capabilities, source_digest32, model_digest, boot_id;
    const char *reset_reason, *board, *hw_revision, *pin_profile;
    const char *fw_name, *fw_version, *model_config, *feature_spec;
    uint8_t window_s, step_s, status_period_s, diag_period_s;
    uint16_t cal_duration_s;
} blr_device_info;

static inline uint16_t blr_info_body(uint8_t *out, uint16_t cap, const blr_device_info *d) {
    blp_wr w; blp_wr_init(&w, out, cap);
    blp_u8(&w, BLP_PROTO_MAJOR); blp_u8(&w, BLP_PROTO_MINOR); blp_u8(&w, d->diagnostic_build ? 1u : 0u); blp_u8(&w, d->security_level);
    blp_u32(&w, d->capabilities);
    blp_u16(&w, BLP_MAX_MESSAGE); blp_u8(&w, BLP_MAX_FRAGMENTS); blp_u8(&w, 0);
    blp_u32(&w, d->source_digest32); blp_u32(&w, d->model_digest); blp_u32(&w, d->boot_id);
    blp_u8(&w, blp_code(BLP_RESET_REASON_NAMES, 17, d->reset_reason));
    blp_u8(&w, blp_code(BLP_BOARD_NAMES, BLP_BOARD_CODES, d->board)); blp_u8(&w, blp_code(BLP_HW_REVISION_NAMES, BLP_BOARD_CODES, d->hw_revision));
    blp_u8(&w, d->window_s); blp_u8(&w, d->step_s); blp_u8(&w, d->status_period_s); blp_u8(&w, d->diag_period_s); blp_u8(&w, 0);
    blp_u16(&w, d->cal_duration_s); blp_u16(&w, 0); blp_u32(&w, 0);
    blp_str(&w, d->fw_name, 24); blp_str(&w, d->fw_version, 16); blp_str(&w, d->model_config, 4);
    blp_str(&w, d->feature_spec, 16); blp_str(&w, d->pin_profile, 40);
    return w.overflow ? 0 : w.n;
}

/* ---- EVENT (16 bytes) ---- */
typedef struct { uint8_t kind, a, b; uint32_t detail, t_ms; } blr_event;

static inline uint16_t blr_event_body(uint8_t *out, uint16_t cap, uint32_t event_seq, const blr_event *e) {
    blp_wr w; blp_wr_init(&w, out, cap);
    blp_u32(&w, event_seq); blp_u8(&w, e->kind); blp_u8(&w, e->a); blp_u8(&w, e->b); blp_u8(&w, 0);
    blp_u32(&w, e->detail); blp_u32(&w, e->t_ms);
    return w.overflow ? 0 : w.n;
}

/* Transition detector: compares the current authoritative state with the previous snapshot and reports each change
   as an event (at most BLR_WATCH_MAX per call). It observes only; it never changes the state it reads. */
#define BLR_WATCH_MAX 6
typedef struct {
    uint8_t started;
    uint8_t rel_state, am_state, cal_outcome, invalidation, power, act_fault;
    uint32_t faults, cal_accepted, cal_rejected, cal_interrupted, invalidations, interlock_raw;
} blr_watch;

static inline int blr_watch_poll(blr_watch *wt, const reliability_manager *rm, const alert_manager *am, uint32_t interlock_raw,
                                 uint8_t act_fault, uint32_t now_ms, blr_event *ev) {
    int n = 0;
    uint32_t f = rel_faults(rm) & 0xFFFFu;
    if (!wt->started) {
        memset(wt, 0, sizeof *wt); wt->started = 1;
        wt->rel_state = (uint8_t)rm->state; wt->am_state = (uint8_t)am->state; wt->faults = f;
        wt->cal_accepted = rm->cal_accepted; wt->cal_rejected = rm->cal_rejected; wt->cal_interrupted = rm->cal_interrupted;
        wt->invalidations = rm->cal_invalidations; wt->power = rm->power_inhibit; wt->interlock_raw = interlock_raw;
        wt->act_fault = act_fault;
        return 0;
    }
#define BLR_EV(k, A, B, D) do { if (n < BLR_WATCH_MAX) { ev[n].kind = (uint8_t)(k); ev[n].a = (uint8_t)(A); ev[n].b = (uint8_t)(B); \
                                ev[n].detail = (uint32_t)(D); ev[n].t_ms = now_ms; n++; } } while (0)
    if (rm->power_inhibit != wt->power) { BLR_EV(BLP_EV_POWER_INTERLOCK, rm->power_inhibit, 0, interlock_raw); wt->power = rm->power_inhibit; }
    if (f != wt->faults) { BLR_EV(BLP_EV_FAULTS, 0, 0, (wt->faults << 16) | f); wt->faults = f; }
    if ((uint8_t)rm->state != wt->rel_state) { BLR_EV(BLP_EV_RELIABILITY_STATE, wt->rel_state, rm->state, 0); wt->rel_state = (uint8_t)rm->state; }
    if ((uint8_t)am->state != wt->am_state) { BLR_EV(BLP_EV_ALERT_STATE, wt->am_state, am->state, 0); wt->am_state = (uint8_t)am->state; }
    if (rm->cal_accepted != wt->cal_accepted || rm->cal_rejected != wt->cal_rejected || rm->cal_interrupted != wt->cal_interrupted) {
        BLR_EV(BLP_EV_CALIBRATION, rm->last_cal_outcome, 0, rm->last_rejection_flags);
        wt->cal_accepted = rm->cal_accepted; wt->cal_rejected = rm->cal_rejected; wt->cal_interrupted = rm->cal_interrupted;
    }
    if (rm->cal_invalidations != wt->invalidations) { BLR_EV(BLP_EV_CAL_INVALIDATED, rm->last_invalidation, 0, 0); wt->invalidations = rm->cal_invalidations; }
    if (act_fault != wt->act_fault) { BLR_EV(BLP_EV_ACTUATOR_FAULT, act_fault, 0, 0); wt->act_fault = act_fault; }
#undef BLR_EV
    return n;
}

#endif /* AURALIS_BLE_RECORDS_H */
