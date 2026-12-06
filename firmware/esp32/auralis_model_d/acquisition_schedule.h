/*
 * acquisition_schedule.h - the 4 Hz EDA sample clock of the sketch (one ADS1115 frame per 250 ms on the host clock),
 * shared by auralis_model_d.ino and the host/device verification harness (device_verification.h), so the stall and
 * missed-tick behaviour that decides EDA sample timestamps is host-tested. Plain C99, no Arduino code.
 *
 * Ticks lie on multiples of the period (250000 us) of the 64-bit host clock (esp_timer_get_time). If the loop stalls,
 * every tick that ended in the meantime is returned in chronological order: the first is the frame that was being
 * accumulated (it ended at the oldest overdue tick), the rest are periods without a frame, which the caller pushes as
 * invalid EDA samples (the EDA clock keeps host time, the filters restart). At most max_ticks are returned; beyond
 * that the clock jumps to the next grid point after `now` and the dropped periods are counted in *skipped.
 * Timestamps returned by successive calls are strictly increasing.
 */
#ifndef AURALIS_ACQUISITION_SCHEDULE_H
#define AURALIS_ACQUISITION_SCHEDULE_H

#include <stdint.h>

typedef struct { int64_t next_us; int64_t period_us; int started; } eda_tick_clock;

static inline void eda_tick_reset(eda_tick_clock *c, int64_t period_us) {
    c->next_us = 0; c->period_us = period_us; c->started = 0;
}

/* Returns the number n of sample periods that ended by `now` (0 if none). They end at *first_us + k * period for
   k = 0 .. n-1, all <= now. */
static inline int eda_tick_poll(eda_tick_clock *c, int64_t now, int max_ticks, int64_t *first_us, int64_t *skipped) {
    *skipped = 0;
    if (!c->started) { c->next_us = (now / c->period_us + 1) * c->period_us; c->started = 1; }
    if (now < c->next_us) return 0;
    *first_us = c->next_us;
    int64_t due = (now - c->next_us) / c->period_us + 1;
    if (due > (int64_t)max_ticks) {
        *skipped = due - (int64_t)max_ticks;
        c->next_us = (now / c->period_us + 1) * c->period_us;
        return max_ticks;
    }
    c->next_us += due * c->period_us;
    return (int)due;
}

#endif /* AURALIS_ACQUISITION_SCHEDULE_H */
