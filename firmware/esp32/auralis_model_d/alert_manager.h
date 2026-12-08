/*
 * alert_manager.h - user-facing alert lifecycle and the single actuator permission / output decision, downstream
 * of the frozen model decision chain. Plain C99, no Arduino code.
 *
 * Stress detection only (WESAD laboratory stressor). Not panic or anxiety detection, not a medical device, no
 * therapeutic claim. Every timing parameter below is a PROVISIONAL prototype safety and usability setting, not a
 * clinically validated intervention setting, and none was tuned on WESAD results.
 *
 * The chain (documentation/system-architecture/embedded-reliability-and-alert-management.md, section 6):
 *   raw model score (logit)  ->  window decision (OP1 threshold)  ->  4-of-5 smoothed decision   [frozen model D]
 *   ->  alert eligibility (VALID window, MONITORING_READY, fresh evidence, re-armed, rate limit)  [this file]
 *   ->  user-facing alert state (IDLE / ACTIVE / INHIBITED / DISMISSED / COOLDOWN)                [this file]
 *   ->  policy output (bounded pulse pattern)  ->  physical command (only with a confirmed actuator, never in the
 *       diagnostic build)                                                                           [this file]
 * The model's score, window decision and smoothed decision are read, never modified.
 *
 * Rules:
 *   - An alert starts only on a VALID window whose smoothed decision is 1, in MONITORING_READY, after at least
 *     AM_FRESH_VALID_WINDOWS consecutive valid windows since the last fault-class inhibition or boot (so the 4-of-5
 *     decision rests only on post-recovery windows), when re-armed (cooldown over, and after a dismissed or
 *     budget-exhausted alert a negative valid window has been seen) and within the rate limit.
 *   - Fault-class conditions (signal loss, sensor fault, not calibrated, calibrating, warm-up/recovery settle,
 *     startup, latched fault) end an active alert immediately (INHIBITED, actuator off in the same service call);
 *     it never resumes: the episode ends and the cooldown applies. Quality-only withholding (DEGRADED_SIGNAL without
 *     an acquisition event) suspends it (INHIBITED); a later VALID positive window resumes the same episode within
 *     its actuation budget, a VALID negative window ends it.
 *   - Dismissal stops the actuator for the current episode only; inference, telemetry and the reliability layer
 *     keep running. The episode ends on a valid negative window (or a fault); then the cooldown applies.
 *   - After a reset everything starts IDLE with no fresh evidence: a stale alert cannot reactivate.
 * Times are uint32_t milliseconds; all comparisons are unsigned differences (exact across the 2^32 wrap).
 */
#ifndef AURALIS_ALERT_MANAGER_H
#define AURALIS_ALERT_MANAGER_H

#include <stdint.h>
#include <string.h>
#include "inference_status.h"
#include "reliability_manager.h"

#define AM_FRESH_VALID_WINDOWS AURALIS_SMOOTH_N   /* 5: the smoother's whole history is post-recovery */
#define AM_RATE_MAX 8

typedef enum { AM_IDLE = 0, AM_ACTIVE, AM_INHIBITED, AM_DISMISSED, AM_COOLDOWN, AM_STATE_COUNT } am_state;
static const char *const AM_STATE_NAMES[AM_STATE_COUNT] = { "idle", "active", "inhibited", "dismissed", "cooldown" };

/* Why the physical actuator is not commanded (bit mask; 0 with an ACTIVE alert in the on phase = commanded). */
enum {
    AM_I_NO_ACTUATOR      = 1u << 0,   /* no confirmed actuator (board_config.h), or timer fault        */
    AM_I_DIAGNOSTIC_BUILD = 1u << 1,   /* diagnostic firmware: actuator never energised                  */
    AM_I_NOT_READY        = 1u << 2,   /* reliability state is not monitoring_ready                       */
    AM_I_INVALID_WINDOW   = 1u << 3,   /* the latest window is not VALID                                 */
    AM_I_SIGNAL_LOSS      = 1u << 4,   /* acquisition event or stale PPG since the latest window          */
    AM_I_NOT_CALIBRATED   = 1u << 5,   /* no valid calibration                                           */
    AM_I_LATCHED_FAULT    = 1u << 6,   /* repeated abnormal resets                                       */
    AM_I_NO_ACTIVE_ALERT  = 1u << 7,   /* user-facing alert state is not ACTIVE                          */
    AM_I_PULSE_GAP        = 1u << 8,   /* active and permitted, but in the off part of the bounded pattern */
    AM_I_POWER_INTERLOCK  = 1u << 9    /* Rev C: USB present, battery low / unknown (power_safety.h)      */
};
#define AM_I_COUNT 10
#define AM_I_PERMISSION_MASK 0x27Fu     /* bits 0-6 and 9: actuator permission conditions */
static const char *const AM_INHIBIT_NAMES[AM_I_COUNT] = {
    "no_actuator", "diagnostic_build", "not_ready", "invalid_window", "signal_loss", "not_calibrated",
    "latched_fault", "no_active_alert", "pulse_gap", "power_interlock"
};

typedef struct {
    uint32_t pulse_on_ms;            /* one actuation pulse                                              */
    uint32_t max_continuous_on_ms;   /* hard cap on any continuous activation (independent of the pattern) */
    uint32_t min_off_ms;             /* minimum interval between two activations                         */
    uint32_t alert_max_active_ms;    /* actuation budget of one alert episode                            */
    uint32_t cooldown_ms;            /* after an episode ends, no new alert before this                  */
    uint32_t rate_window_ms;         /* rate limit window                                                */
    uint8_t  max_alerts_per_window;  /* at most this many alert starts per rate window (<= AM_RATE_MAX)    */
} am_config;

/* PROVISIONAL defaults (rationale: design document section 6.3). */
static inline void am_default_config(am_config *c) {
    c->pulse_on_ms = 1000u; c->max_continuous_on_ms = 2000u; c->min_off_ms = 4000u;
    c->alert_max_active_ms = 60000u; c->cooldown_ms = 300000u;
    c->rate_window_ms = 3600000u; c->max_alerts_per_window = 4u;
}

/* 1 if the configuration is internally consistent and bounded. */
static inline int am_config_valid(const am_config *c) {
    return c->pulse_on_ms > 0 && c->pulse_on_ms <= c->max_continuous_on_ms && c->max_continuous_on_ms <= 10000u &&
           c->min_off_ms >= c->pulse_on_ms && c->alert_max_active_ms >= c->pulse_on_ms &&
           c->alert_max_active_ms <= 600000u && c->cooldown_ms <= 86400000u && c->rate_window_ms > 0 &&
           c->rate_window_ms <= 86400000u && c->max_alerts_per_window >= 1 && c->max_alerts_per_window <= AM_RATE_MAX;
}

/* What the alert manager needs to know about the device (from the reliability manager). */
typedef struct {
    rel_state state;
    uint8_t window_valid;      /* latest window VALID                                   */
    uint8_t signal_loss;       /* acquisition event / stale PPG since the latest window  */
    uint8_t cal_valid;
    uint8_t latched;
    uint8_t loss_window;       /* latest window degraded by an acquisition event         */
    uint8_t power_inhibit;     /* Rev C power interlock active                           */
} am_context;

static inline am_context am_context_from(const reliability_manager *rm, const inference_pipeline *ip) {
    am_context c;
    c.state = rm->state; c.window_valid = (uint8_t)(rm->window_class == REL_WC_VALID);
    c.signal_loss = rm->loss_now; c.cal_valid = (uint8_t)rel_calibration_valid(ip); c.latched = rm->latched;
    c.loss_window = (uint8_t)(rm->window_class == REL_WC_DEGRADED_LOSS);
    c.power_inhibit = rm->power_inhibit;
    return c;
}

/* Fault-class: any non-ready state other than quality-only degradation, or an acquisition event. */
static inline int am_fault_class(const am_context *c) {
    if (c->signal_loss || c->latched || c->loss_window || c->power_inhibit) return 1;
    return c->state != REL_MONITORING_READY && c->state != REL_DEGRADED_SIGNAL;
}

typedef struct {
    am_config cfg;
    uint8_t hw_actuator, diagnostic_build;
    am_state state;
    uint8_t inhibit_fault;          /* INHIBITED kind: 1 fault-class (episode over), 0 quality (may resume) */
    uint8_t fresh_valid;            /* consecutive VALID windows since the last fault-class condition       */
    uint8_t rearm_needs_negative;   /* a valid negative window must be seen before the next alert           */
    uint32_t state_since_ms, episode_start_ms, cooldown_start_ms;
    /* output (policy = what the pattern asks for; commanded = what the pin is told) */
    uint8_t policy_on, commanded_on, ever_on;
    uint32_t on_since_ms, off_since_ms;
    uint32_t inhibit;               /* AM_I_* bits at the last service                                      */
    /* rate limit: start times of recent alerts */
    uint32_t starts_ms[AM_RATE_MAX]; uint8_t starts_used[AM_RATE_MAX];
    /* counters */
    uint32_t alerts_started, alerts_resumed, alerts_ended, dismissals, rate_limited, budget_exhausted,
             fault_inhibitions, quality_inhibitions, activations, max_on_trips;
} alert_manager;

static inline void am_init(alert_manager *am, const am_config *cfg, int hw_actuator, int diagnostic_build, uint32_t now_ms) {
    memset(am, 0, sizeof *am);
    am_default_config(&am->cfg);
    if (cfg && am_config_valid(cfg)) am->cfg = *cfg;     /* an invalid configuration falls back to the defaults */
    am->hw_actuator = (uint8_t)(hw_actuator != 0); am->diagnostic_build = (uint8_t)(diagnostic_build != 0);
    am->state = AM_IDLE; am->state_since_ms = now_ms; am->off_since_ms = now_ms;
    am->inhibit = AM_I_NO_ACTIVE_ALERT;
}

static inline void am__set(alert_manager *am, am_state s, uint32_t now_ms) {
    if (am->state != s) { am->state = s; am->state_since_ms = now_ms; }
}

static inline void am__end_episode(alert_manager *am, uint32_t cooldown_start_ms, int needs_negative, uint32_t now_ms) {
    am->alerts_ended++; am->cooldown_start_ms = cooldown_start_ms;
    if (needs_negative) am->rearm_needs_negative = 1;
    am__set(am, AM_COOLDOWN, now_ms);
}

static inline void am__expire_starts(alert_manager *am, uint32_t now_ms) {
    for (int i = 0; i < AM_RATE_MAX; i++)
        if (am->starts_used[i] && (uint32_t)(now_ms - am->starts_ms[i]) >= am->cfg.rate_window_ms) am->starts_used[i] = 0;
}

static inline int am__rate_ok(alert_manager *am, uint32_t now_ms) {
    am__expire_starts(am, now_ms);
    int n = 0; for (int i = 0; i < AM_RATE_MAX; i++) n += am->starts_used[i];
    return n < am->cfg.max_alerts_per_window;
}

static inline void am__record_start(alert_manager *am, uint32_t now_ms) {
    for (int i = 0; i < AM_RATE_MAX; i++) if (!am->starts_used[i]) { am->starts_used[i] = 1; am->starts_ms[i] = now_ms; return; }
}

static inline void am__inhibit(alert_manager *am, int fault, uint32_t now_ms) {
    am->inhibit_fault = (uint8_t)(fault != 0);
    if (fault) am->fault_inhibitions++; else am->quality_inhibitions++;
    am__set(am, AM_INHIBITED, now_ms);
}

/* Apply a fault-class condition immediately (service and window paths). */
static inline void am__apply_fault(alert_manager *am, uint32_t now_ms) {
    am->fresh_valid = 0;
    if (am->state == AM_ACTIVE) am__inhibit(am, 1, now_ms);
    else if (am->state == AM_INHIBITED && !am->inhibit_fault) { am->inhibit_fault = 1; am->fault_inhibitions++; }
    else if (am->state == AM_DISMISSED) am__end_episode(am, now_ms, 1, now_ms);
}

/* One completed window (after rel_on_window). st is the pipeline status, unchanged. */
static inline void am_on_window(alert_manager *am, const am_context *c, const auralis_inference_status *st, uint32_t now_ms) {
    int ok = c->state == REL_MONITORING_READY && st->inference == AURALIS_INFERENCE_VALID && c->window_valid;
    int positive = ok && st->smoothed_alert;
    if (am_fault_class(c)) am__apply_fault(am, now_ms);
    else if (ok && am->fresh_valid < 255) am->fresh_valid++;
    if (ok && !positive) am->rearm_needs_negative = 0;

    switch (am->state) {
    case AM_IDLE:
        if (positive && am->fresh_valid >= AM_FRESH_VALID_WINDOWS && !am->rearm_needs_negative) {
            if (am__rate_ok(am, now_ms)) {
                am__record_start(am, now_ms); am->alerts_started++; am->episode_start_ms = now_ms;
                am__set(am, AM_ACTIVE, now_ms);
            } else am->rate_limited++;
        }
        break;
    case AM_ACTIVE:
        if (!ok) am__inhibit(am, am_fault_class(c), now_ms);
        else if (!positive) am__end_episode(am, now_ms, 0, now_ms);
        break;
    case AM_INHIBITED:
        if (ok) {
            if (!am->inhibit_fault && positive) { am->alerts_resumed++; am__set(am, AM_ACTIVE, now_ms); }
            else am__end_episode(am, am->inhibit_fault ? am->state_since_ms : now_ms, 0, now_ms);
        }
        break;
    case AM_DISMISSED:
        if (ok && !positive) am__end_episode(am, now_ms, 0, now_ms);
        break;
    default: break;   /* COOLDOWN: timed in am_service */
    }
}

/* User dismissal. Returns 1 if an alert was dismissed. Monitoring is not affected. */
static inline int am_dismiss(alert_manager *am, uint32_t now_ms) {
    if (am->state != AM_ACTIVE && !(am->state == AM_INHIBITED && !am->inhibit_fault)) return 0;
    am->dismissals++; am->rearm_needs_negative = 1;
    am__set(am, AM_DISMISSED, now_ms);
    am->policy_on = 0; am->commanded_on = 0;
    return 1;
}

/* Per-loop service: immediate inhibition, timers, bounded pulse pattern and the final permission decision.
   Returns the physical command (1 = drive the actuator). */
static inline int am_service(alert_manager *am, const am_context *c, uint32_t now_ms) {
    if (am_fault_class(c)) am__apply_fault(am, now_ms);   /* idempotent: fresh evidence reset, active alert ended */
    if (am->state == AM_ACTIVE && (uint32_t)(now_ms - am->episode_start_ms) >= am->cfg.alert_max_active_ms) {
        am->budget_exhausted++;
        am__end_episode(am, now_ms, 1, now_ms);
    }
    if (am->state == AM_COOLDOWN && (uint32_t)(now_ms - am->cooldown_start_ms) >= am->cfg.cooldown_ms) am__set(am, AM_IDLE, now_ms);
    am__expire_starts(am, now_ms);

    /* permission: every safety condition except the pattern */
    uint32_t inh = 0;
    if (!am->hw_actuator) inh |= AM_I_NO_ACTUATOR;
    if (am->diagnostic_build) inh |= AM_I_DIAGNOSTIC_BUILD;
    if (c->state != REL_MONITORING_READY) inh |= AM_I_NOT_READY;
    if (!c->window_valid) inh |= AM_I_INVALID_WINDOW;
    if (c->signal_loss) inh |= AM_I_SIGNAL_LOSS;
    if (!c->cal_valid) inh |= AM_I_NOT_CALIBRATED;
    if (c->latched) inh |= AM_I_LATCHED_FAULT;
    if (am->state != AM_ACTIVE) inh |= AM_I_NO_ACTIVE_ALERT;
    if (c->power_inhibit) inh |= AM_I_POWER_INTERLOCK;

    /* bounded pattern on the policy output (simulated when no actuator is permitted) */
    int software_ok = !(inh & (AM_I_PERMISSION_MASK & ~(uint32_t)(AM_I_NO_ACTUATOR | AM_I_DIAGNOSTIC_BUILD))) &&
                      am->state == AM_ACTIVE;
    if (software_ok) {
        if (am->policy_on) {
            uint32_t on_for = (uint32_t)(now_ms - am->on_since_ms);
            if (on_for >= am->cfg.max_continuous_on_ms) { am->max_on_trips++; am->policy_on = 0; am->off_since_ms = now_ms; }
            else if (on_for >= am->cfg.pulse_on_ms) { am->policy_on = 0; am->off_since_ms = now_ms; }
        } else if (!am->ever_on || (uint32_t)(now_ms - am->off_since_ms) >= am->cfg.min_off_ms) {
            am->policy_on = 1; am->ever_on = 1; am->on_since_ms = now_ms; am->activations++;
        }
    } else if (am->policy_on) {
        am->policy_on = 0; am->off_since_ms = now_ms;
    }
    if (am->state == AM_ACTIVE && !am->policy_on && !(inh & AM_I_PERMISSION_MASK)) inh |= AM_I_PULSE_GAP;
    am->inhibit = inh;
    am->commanded_on = (uint8_t)(am->policy_on && !(inh & AM_I_PERMISSION_MASK));
    return am->commanded_on;
}

/* Actuator permission (every safety condition except an active alert and the pulse pattern). */
static inline int am_actuator_permitted(const alert_manager *am) { return !(am->inhibit & AM_I_PERMISSION_MASK); }

/* Remaining cooldown in ms (0 when not cooling down). */
static inline uint32_t am_cooldown_remaining(const alert_manager *am, uint32_t now_ms) {
    if (am->state != AM_COOLDOWN) return 0;
    uint32_t e = (uint32_t)(now_ms - am->cooldown_start_ms);
    return e >= am->cfg.cooldown_ms ? 0 : am->cfg.cooldown_ms - e;
}

#endif /* AURALIS_ALERT_MANAGER_H */
