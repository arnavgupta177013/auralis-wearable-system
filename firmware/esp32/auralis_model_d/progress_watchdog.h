/*
 * progress_watchdog.h - decides whether the firmware has made MEANINGFUL progress, and therefore whether the ESP-IDF
 * task watchdog (TWDT) may be fed. Plain C99, no Arduino code; the sketch owns the TWDT user handle and calls
 * esp_task_wdt_reset_user() only when pw_check() returns 1.
 *
 * Design (documentation/system-architecture/embedded-reliability-and-alert-management.md, section 5):
 *   - The TWDT itself is initialised by ESP-IDF at start-up with the pinned core's sdkconfig (both targets:
 *     CONFIG_ESP_TASK_WDT_INIT=1, timeout 5 s, panic -> reset). The firmware does not reconfigure it, does not
 *     subscribe the Arduino loop task (the core's per-loop() reset is an unrelated periodic callback), and does not
 *     touch the idle-task subscriptions. It adds one TWDT *user* that is fed from here.
 *   - Progress = named checkpoints marked by the code that does the work: the MAX30100 poll deadline was serviced,
 *     an EDA tick was processed (marked whatever the sensor health: a faulted sensor is recovered, not reset). A checkpoint
 *     counts as fresh for PW_STALE_MS after it was marked. The feed is withheld while any REQUIRED checkpoint is
 *     stale, so a loop that keeps running but stops acquiring also ends in a watchdog reset.
 *   - PW_STALE_MS (2500 ms) exceeds the longest legitimate path between two marks: one MAX30100 re-initialisation on
 *     a stuck bus, ~30 I2C transactions x 50 ms Wire time-out + 40 ms reset polling ~= 1.6 s, plus one loop of the
 *     other services (< 0.5 s under the same fault). Worst-case detection: stale limit + TWDT timeout = 7.5 s;
 *     a complete hang of the loop task: 5 s after the last feed.
 * Times are uint32_t milliseconds; every comparison is an unsigned difference, exact across the 2^32 wrap.
 */
#ifndef AURALIS_PROGRESS_WATCHDOG_H
#define AURALIS_PROGRESS_WATCHDOG_H

#include <stdint.h>
#include <string.h>

enum {
    PW_CP_PPG_SERVICE = 0,     /* MAX30100 poll deadline serviced (polled, or skipped by the recovery back-off)    */
    PW_CP_EDA_TICK,            /* a 4 Hz EDA tick processed (frame closed and pushed, or zero-step sample)         */
    PW_CP_DIAG_STEP,           /* reserved (not required by either build at present: the diagnostic build
                                  subscribes the watchdog user only during live runs, with PW_CP_ACQUISITION)     */
    PW_CP_COUNT
};
#define PW_CP_ACQUISITION ((1u << PW_CP_PPG_SERVICE) | (1u << PW_CP_EDA_TICK))
#define PW_STALE_MS 2500u

static const char *const PW_CP_NAMES[PW_CP_COUNT] = { "ppg_service", "eda_tick", "diag_step" };

typedef struct {
    uint32_t required;                 /* checkpoints that must all be fresh for a feed                         */
    uint32_t last_ms[PW_CP_COUNT];
    uint32_t stale_ms;
    uint32_t max_gap_ms[PW_CP_COUNT];  /* longest observed gap between two marks (observability, not a decision) */
    uint8_t  marked[PW_CP_COUNT];
    uint32_t feeds, withheld, stall_events;
    uint32_t stalled_mask;             /* required checkpoints stale at the last check (0 = healthy)            */
} progress_watchdog;

static inline void pw_init(progress_watchdog *pw, uint32_t required, uint32_t now_ms) {
    memset(pw, 0, sizeof *pw);
    pw->stale_ms = PW_STALE_MS;
    pw->required = required;
    for (int i = 0; i < PW_CP_COUNT; i++) pw->last_ms[i] = now_ms;   /* grace: one stale period from start */
}

static inline void pw_mark(progress_watchdog *pw, int cp, uint32_t now_ms) {
    if (cp < 0 || cp >= PW_CP_COUNT) return;
    uint32_t gap = (uint32_t)(now_ms - pw->last_ms[cp]);
    if (pw->marked[cp] && gap > pw->max_gap_ms[cp]) pw->max_gap_ms[cp] = gap;
    pw->last_ms[cp] = now_ms; pw->marked[cp] = 1;
}

/* Change the required set; newly required checkpoints start fresh (no false stall at a mode change). */
static inline void pw_require(progress_watchdog *pw, uint32_t required, uint32_t now_ms) {
    for (int i = 0; i < PW_CP_COUNT; i++)
        if ((required & (1u << i)) && !(pw->required & (1u << i))) pw->last_ms[i] = now_ms;
    pw->required = required;
}

static inline int pw_fresh(const progress_watchdog *pw, int cp, uint32_t now_ms) {
    return (uint32_t)(now_ms - pw->last_ms[cp]) < pw->stale_ms;
}

/* 1: every required checkpoint is fresh, the watchdog may be fed. 0: feed withheld (stall). */
static inline int pw_check(progress_watchdog *pw, uint32_t now_ms) {
    uint32_t stale = 0;
    for (int i = 0; i < PW_CP_COUNT; i++)
        if ((pw->required & (1u << i)) && !pw_fresh(pw, i, now_ms)) stale |= 1u << i;
    if (stale && !pw->stalled_mask) pw->stall_events++;
    pw->stalled_mask = stale;
    if (stale || !pw->required) { pw->withheld++; return 0; }
    pw->feeds++;
    return 1;
}

#endif /* AURALIS_PROGRESS_WATCHDOG_H */
