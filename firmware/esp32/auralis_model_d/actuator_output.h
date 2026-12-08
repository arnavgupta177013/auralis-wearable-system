/*
 * actuator_output.h - fail-closed output stage of the alert actuator: the pin goes HIGH only while a one-shot
 * off-timer has been created and armed for that activation. Plain C99, no Arduino code: GPIO, timer, clock and
 * critical section come in through ao_hal (auralis_model_d.ino; tests: test/reliability_tests.c, group "timer").
 *
 * Scope: this is a software cut-off. It depends on the MCU running, on the esp_timer task being dispatched and on the
 * external driver circuit; it is not an independent or electrically validated hardware cut-off.
 *
 * Backends: pin_high / pin_low either write a GPIO (DevKit LED) or, on the Rev C motor, connect the pin to a PWM
 * signal that runs continuously at the approved duty / reconnect it to the GPIO output latch held LOW (GPIO matrix
 * routing: register writes, safe inside the critical section and independent of the PWM peripheral's state). A PWM
 * initialisation error is reported through ao_init() as an output-initialisation fault: same latch, never driven.
 *
 * Rules:
 *   - No timer, no output: a creation, arm or stop error latches a fault. The pin stays LOW and is not driven again
 *     until the device is reset; ao_take_fault() also withdraws the alert manager's actuator permission.
 *   - The timer is armed first; the pin is written HIGH under the lock, and only if the timer has not expired since.
 *   - A callback acts only when the current activation's deadline has passed. An earlier callback is a late one from a
 *     previous activation (the current one has its own armed timer) and is only counted.
 *   - After a cap trip the pin stays LOW until an off command.
 *   - Stopping a timer that is not running is normal only once the deadline has passed (it has just expired).
 * ao_set() has one caller (the loop task); ao_timer_expired() may run on another task or core at any time. All pin
 * writes and shared state are under the lock; the timer functions are called outside it. Nothing blocks.
 */
#ifndef AURALIS_ACTUATOR_OUTPUT_H
#define AURALIS_ACTUATOR_OUTPUT_H

#include <stdint.h>
#include <string.h>
#include "alert_manager.h"

#define AO_ERR_NOT_RUNNING 0x103     /* ESP_ERR_INVALID_STATE: esp_timer_stop() on a timer that is not armed */

typedef enum { AO_FAULT_NONE = 0, AO_FAULT_TIMER_CREATE, AO_FAULT_TIMER_START, AO_FAULT_TIMER_STOP,
               AO_FAULT_OUTPUT_INIT } ao_fault;
#define AO_FAULT_COUNT 5
static const char *const AO_FAULT_NAMES[AO_FAULT_COUNT] = { "none", "timer create", "timer start", "timer stop",
                                                            "output init" };
/* Stable machine names for device status (index = ao_fault). */
static const char *const AO_FAULT_IDS[AO_FAULT_COUNT] = { "none", "timer_create", "timer_start", "timer_stop",
                                                          "output_init" };
enum { AO_OFF = 0, AO_ARMING, AO_ON };

typedef struct {
    void (*pin_low)(void);
    void (*pin_high)(void);
    int (*timer_start)(uint64_t us);   /* one-shot; 0 = armed, anything else = not armed */
    int (*timer_stop)(void);           /* 0 = stopped, AO_ERR_NOT_RUNNING, or another error */
    int64_t (*now_us)(void);           /* the monotonic clock the timer runs on */
    void (*lock)(void);
    void (*unlock)(void);
} ao_hal;

typedef struct {
    const ao_hal *hal;                 /* NULL until ao_init(): nothing is ever driven */
    ao_fault fault;                    /* latched until the next ao_init() (device reset) */
    int fault_rc;
    uint8_t fault_taken;
    volatile uint8_t phase, tripped;
    volatile int64_t deadline_us;      /* earliest time the current activation's timer can expire */
    volatile uint32_t cap_trips, stale_callbacks;
} actuator_output;

static inline void ao__fault(actuator_output *ao, ao_fault f, int rc) {
    if (ao->fault == AO_FAULT_NONE) { ao->fault = f; ao->fault_rc = rc; }
}

/* create_rc: result of creating the one-shot timer (0 = created). */
static inline void ao_init(actuator_output *ao, const ao_hal *hal, int create_rc) {
    memset(ao, 0, sizeof *ao);
    ao->hal = hal;
    hal->pin_low();
    if (create_rc != 0) ao__fault(ao, AO_FAULT_TIMER_CREATE, create_rc);
}

/* output_rc: result of initialising the output backend (PWM peripheral; 0 = ready). A failure latches the fault:
   the pin is forced LOW and never driven until reset. */
static inline void ao_init_backend(actuator_output *ao, const ao_hal *hal, int create_rc, int output_rc) {
    ao_init(ao, hal, create_rc);
    if (output_rc != 0) { ao__fault(ao, AO_FAULT_OUTPUT_INIT, output_rc); hal->pin_low(); }
}

static inline void ao__off(actuator_output *ao) {
    const ao_hal *h = ao->hal;
    h->lock();
    int armed = ao->phase != AO_OFF;
    int64_t deadline = ao->deadline_us;
    h->pin_low(); ao->phase = AO_OFF; ao->tripped = 0;
    h->unlock();
    if (!armed) return;
    int rc = h->timer_stop();
    if (rc != 0 && !(rc == AO_ERR_NOT_RUNNING && h->now_us() >= deadline)) ao__fault(ao, AO_FAULT_TIMER_STOP, rc);
}

/* Apply the alert manager's command; max_on_us is the continuous-on cap of one activation. */
static inline void ao_set(actuator_output *ao, int on, uint64_t max_on_us) {
    const ao_hal *h = ao->hal;
    if (!h) return;
    if (!on) { ao__off(ao); return; }
    if (ao->fault != AO_FAULT_NONE) return;
    h->lock();
    if (ao->phase != AO_OFF || ao->tripped) { h->unlock(); return; }     /* never re-arm or extend a running cap */
    ao->phase = AO_ARMING;
    ao->deadline_us = h->now_us() + (int64_t)max_on_us;
    h->unlock();
    int rc = h->timer_start(max_on_us);
    if (rc != 0) {                                                       /* not armed: never energise */
        ao__fault(ao, AO_FAULT_TIMER_START, rc);
        h->lock(); h->pin_low(); ao->phase = AO_OFF; h->unlock();
        (void)h->timer_stop();                                           /* best effort; the fault is latched */
        return;
    }
    h->lock();
    if (ao->phase == AO_ARMING && h->now_us() < ao->deadline_us) { h->pin_high(); ao->phase = AO_ON; }
    h->unlock();
}

/* The one-shot timer's callback. */
static inline void ao_timer_expired(actuator_output *ao) {
    const ao_hal *h = ao->hal;
    if (!h) return;
    h->lock();
    if (ao->phase == AO_OFF) { h->pin_low(); ao->stale_callbacks++; }
    else if (h->now_us() < ao->deadline_us) ao->stale_callbacks++;
    else { h->pin_low(); ao->phase = AO_OFF; ao->tripped = 1; ao->cap_trips++; }
    h->unlock();
}

/* 1 once per latched fault (report it then). The alert manager loses its actuator permission and command. */
static inline int ao_take_fault(actuator_output *ao, alert_manager *am) {
    if (ao->fault == AO_FAULT_NONE || ao->fault_taken) return 0;
    ao->fault_taken = 1;
    am->hw_actuator = 0; am->commanded_on = 0; am->inhibit |= AM_I_NO_ACTUATOR;
    return 1;
}

#endif /* AURALIS_ACTUATOR_OUTPUT_H */
