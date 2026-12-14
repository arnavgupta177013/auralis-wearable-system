/*
 * power_safety.h - USB / battery safety interlock of the P4-family perfboard. Plain C99, no Arduino code (the sketch
 * reads USB_DET and, where a divider is fitted, the battery ADC and feeds the readings in; host tests:
 * test/perfboard_tests.c, group "power").
 *
 * Policy: physiological monitoring and electrode excitation (and therefore any alert and the motor) are permitted
 * only in a CONFIRMED BATTERY-ONLY condition:
 *   - power sensing is configured (board_config.h AURALIS_P4_POWER_SENSE; as-built: USB detection confirmed);
 *   - USB_DET has read "absent" continuously for usb_absent_ms, and the USB Serial/JTAG controller (when the caller
 *     can query it) does not report a connected host. Any "present" reading inhibits at once (fast to inhibit,
 *     slow to release); an unreadable or inconsistent reading counts as unknown and also inhibits;
 *   - a valid, fresh, plausible battery voltage whose filtered value is not low. Low: filtered < low_mv. The low
 *     state is left only after the filtered value has stayed >= release_mv for release_ms (hysteresis + dwell). The
 *     state starts LOW (conservative): a battery must first prove it is above release_mv.
 *   - battery-voltage sensing is FITTED (cfg.battery_fitted). A board without a divider (the as-built P4 perfboard)
 *     reports reason "battery_not_fitted" permanently: an unsupported capability, distinct from "battery_unknown" (a
 *     fitted divider without a valid, fresh reading: a temporary failure) and from "battery_low" (a measured low
 *     voltage). No reading is ever accepted on such a board and no voltage, percentage or state is substituted, so
 *     the battery-only condition can never be confirmed: monitoring, excitation and the actuator stay inhibited
 *     (the diagnostic bench override, resistor fixtures only, is the sole exception, as before).
 * Every change from permitted to inhibited increments `epoch`; the sketch then stops the excitation at once,
 * discards the calibration and restarts acquisition from the zero step when the condition is met again, so no
 * stale inference or alert can resume across an interlock.
 *
 * Limits (documented, not solvable in firmware): a simple digital USB_DET cannot detect an open divider, a missing
 * VBUS connection or a pin stuck LOW - all read as "absent". The host-connection cross-check only sees a USB host
 * that enumerates (not a charger). Firmware inhibition is not an electrical isolation and does not replace the
 * battery protection circuit. Battery voltage is not calibrated: no state of charge is derived from it.
 * All thresholds are PROVISIONAL engineering settings (P4 document: 3.4 V inhibit; operating range 3.4-4.2 V).
 */
#ifndef AURALIS_POWER_SAFETY_H
#define AURALIS_POWER_SAFETY_H

#include <stdint.h>
#include <string.h>

#define PS_FILTER_N 4

enum {
    PS_R_NOT_SENSED      = 1u << 0,   /* power sensing not configured or not confirmed                  */
    PS_R_USB_PRESENT     = 1u << 1,   /* USB_DET reads present (or a USB host is connected)             */
    PS_R_USB_UNKNOWN     = 1u << 2,   /* no / unreadable / inconsistent USB detection                   */
    PS_R_USB_SETTLING    = 1u << 3,   /* absent, but not yet for usb_absent_ms                          */
    PS_R_BATTERY_UNKNOWN = 1u << 4,   /* no valid, fresh, plausible battery reading (filter not full)   */
    PS_R_BATTERY_LOW     = 1u << 5,   /* filtered battery voltage low, or not yet recovered             */
    PS_R_BATTERY_NOT_FITTED = 1u << 6 /* the board has no battery-voltage divider (capability absent)    */
};
#define PS_R_COUNT 7
static const char *const PS_REASON_NAMES[PS_R_COUNT] = {
    "not_sensed", "usb_present", "usb_unknown", "usb_settling", "battery_unknown", "battery_low", "battery_not_fitted"
};

typedef enum { PS_USB_UNKNOWN = 0, PS_USB_ABSENT, PS_USB_PRESENT } ps_usb;
static const char *const PS_USB_NAMES[3] = { "unknown", "absent", "present" };

typedef struct {
    uint32_t usb_absent_ms;       /* absent this long before battery-only is accepted                       */
    uint32_t batt_low_mv;         /* inhibit below (filtered)                                               */
    uint32_t batt_release_mv;     /* recover only at or above ...                                           */
    uint32_t batt_release_ms;     /* ... for this long                                                      */
    uint32_t batt_min_mv, batt_max_mv;   /* plausibility of one reading (outside: invalid, filter cleared)  */
    uint32_t batt_stale_ms;       /* no valid reading for this long: unknown                                */
    uint8_t battery_fitted;       /* 0: no battery divider on this board (capability, not a failure)        */
} ps_config;

/* PROVISIONAL defaults. 3.40 V is the P4 document's inhibit level; 100 mV hysteresis and 10 s dwell keep the
   state from oscillating under load steps and ADC noise; 2.5-4.5 V brackets a single Li-Po cell with margin. */
static inline void ps_default_config(ps_config *c) {
    c->usb_absent_ms = 2000u; c->batt_low_mv = 3400u; c->batt_release_mv = 3500u; c->batt_release_ms = 10000u;
    c->batt_min_mv = 2500u; c->batt_max_mv = 4500u; c->batt_stale_ms = 3000u;
    c->battery_fitted = 1u;
}

typedef struct {
    ps_config cfg;
    uint8_t sensed;                       /* power sensing configured                                       */
    uint8_t bench_override;               /* bench-only diagnostic configuration (never on a person)        */
    ps_usb usb;                           /* debounced USB state                                            */
    uint8_t usb_raw_seen, usb_absent_run, host_conflict;
    uint32_t usb_absent_since_ms;
    uint32_t batt_mv[PS_FILTER_N]; uint8_t batt_n, batt_head;
    uint8_t batt_have, batt_low;          /* batt_low starts 1                                              */
    uint32_t batt_last_valid_ms, batt_above_since_ms; uint8_t batt_above;
    uint32_t batt_filtered_mv;
    uint32_t reasons;                     /* PS_R_* at the last ps_service()                                */
    uint8_t permitted;                    /* reasons == 0 (bench override: always, reasons still reported)  */
    uint32_t epoch;                       /* number of permitted -> inhibited transitions                   */
    uint32_t usb_events, low_events, invalid_readings, host_conflicts;
    uint32_t unfitted_readings;           /* readings offered although no divider is fitted (all refused)   */
} power_safety;

static inline void ps_init(power_safety *p, const ps_config *cfg, int sensed, int bench_override, uint32_t now_ms) {
    memset(p, 0, sizeof *p);
    ps_default_config(&p->cfg);
    if (cfg) p->cfg = *cfg;
    p->sensed = (uint8_t)(sensed != 0); p->bench_override = (uint8_t)(bench_override != 0);
    p->usb = PS_USB_UNKNOWN; p->batt_low = 1; p->batt_last_valid_ms = now_ms;
    p->reasons = PS_R_NOT_SENSED | PS_R_USB_UNKNOWN |
                 (p->cfg.battery_fitted ? (PS_R_BATTERY_UNKNOWN | PS_R_BATTERY_LOW) : PS_R_BATTERY_NOT_FITTED);
}

/* One USB_DET reading: level 1 = VBUS present, 0 = absent, -1 = unreadable. host: 1 = a USB host is connected
   (USB Serial/JTAG), 0 = none, -1 = not known. */
static inline void ps_note_usb(power_safety *p, int level, int host, uint32_t now_ms) {
    p->usb_raw_seen = 1;
    if (level < 0) { p->usb = PS_USB_UNKNOWN; p->usb_absent_run = 0; return; }
    if (level > 0 || host > 0) {
        if (level == 0 && host > 0) { p->host_conflicts++; p->host_conflict = 1; p->usb = PS_USB_UNKNOWN; }
        else { if (p->usb != PS_USB_PRESENT) p->usb_events++; p->usb = PS_USB_PRESENT; p->host_conflict = 0; }
        p->usb_absent_run = 0;
        return;
    }
    p->host_conflict = 0;
    if (!p->usb_absent_run) { p->usb_absent_run = 1; p->usb_absent_since_ms = now_ms; }
    p->usb = PS_USB_ABSENT;
}

/* One battery reading in mV (the ADC average of one measurement burst); negative = ADC error. */
static inline void ps_note_battery(power_safety *p, long mv, uint32_t now_ms) {
    if (!p->cfg.battery_fitted) { p->unfitted_readings++; return; }   /* never a substitute value: refused */
    if (mv < 0 || (uint32_t)mv < p->cfg.batt_min_mv || (uint32_t)mv > p->cfg.batt_max_mv) {
        p->invalid_readings++; p->batt_n = 0; p->batt_head = 0; p->batt_have = 0; p->batt_above = 0;
        return;
    }
    p->batt_mv[p->batt_head] = (uint32_t)mv; p->batt_head = (uint8_t)((p->batt_head + 1) % PS_FILTER_N);
    if (p->batt_n < PS_FILTER_N) p->batt_n++;
    p->batt_last_valid_ms = now_ms;
    if (p->batt_n < PS_FILTER_N) { p->batt_have = 0; return; }
    uint32_t s = 0; for (int i = 0; i < PS_FILTER_N; i++) s += p->batt_mv[i];
    p->batt_filtered_mv = s / PS_FILTER_N; p->batt_have = 1;
    if (p->batt_filtered_mv < p->cfg.batt_low_mv) {
        if (!p->batt_low) p->low_events++;
        p->batt_low = 1; p->batt_above = 0;
    } else if (p->batt_low) {
        if (p->batt_filtered_mv >= p->cfg.batt_release_mv) {
            if (!p->batt_above) { p->batt_above = 1; p->batt_above_since_ms = now_ms; }
            else if ((uint32_t)(now_ms - p->batt_above_since_ms) >= p->cfg.batt_release_ms) p->batt_low = 0;
        } else p->batt_above = 0;
    }
}

/* Evaluate the interlock. Returns 1 when monitoring and excitation are permitted. */
static inline int ps_service(power_safety *p, uint32_t now_ms) {
    uint32_t r = 0;
    if (!p->sensed) r |= PS_R_NOT_SENSED;
    if (p->usb == PS_USB_PRESENT) r |= PS_R_USB_PRESENT;
    else if (p->usb == PS_USB_UNKNOWN || !p->usb_raw_seen) r |= PS_R_USB_UNKNOWN;
    else if ((uint32_t)(now_ms - p->usb_absent_since_ms) < p->cfg.usb_absent_ms) r |= PS_R_USB_SETTLING;
    if ((uint32_t)(now_ms - p->batt_last_valid_ms) >= p->cfg.batt_stale_ms) { p->batt_have = 0; p->batt_n = 0; p->batt_above = 0; }
    if (!p->cfg.battery_fitted) r |= PS_R_BATTERY_NOT_FITTED;   /* capability absent: inhibits permanently */
    else {
        if (!p->batt_have) r |= PS_R_BATTERY_UNKNOWN;
        if (p->batt_low) r |= PS_R_BATTERY_LOW;
    }
    int ok = p->bench_override ? 1 : r == 0;          /* bench: resistor fixtures only, reasons still reported */
    if (p->permitted && !ok) p->epoch++;
    p->reasons = r; p->permitted = (uint8_t)ok;
    return ok;
}

/* Battery state for reports: "not_fitted" (no divider on this board), "unknown", "low", "recovering" (above release,
   dwell running), "ok". */
static inline const char *ps_battery_state(const power_safety *p) {
    if (!p->cfg.battery_fitted) return "not_fitted";
    if (!p->batt_have) return "unknown";
    if (p->batt_low) return p->batt_above ? "recovering" : "low";
    return "ok";
}

#endif /* AURALIS_POWER_SAFETY_H */
