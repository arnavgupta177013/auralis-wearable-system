/*
 * eda_excitation.h - switched EDA excitation of the P1 perfboard (two channels: wrist and finger) and the ADS1115
 * conversion gating that goes with it. Plain C99, no Arduino code: GPIO operations come in through edx_hal
 * (auralis_model_d.ino; host tests: test/perfboard_tests.c with a simulated GPIO that checks every step).
 *
 * Circuit (P1 perfboard assembly manual rev P1, 11 Dec 2026, schematic p. 12; not yet checked on the assembled board):
 *     EXC pin -- R_exc 100k (R3/R5) -- electrode E1 ~ skin ~ electrode E2 --+-- R_sense 330k (R4/R6) -- RET pin
 *                                                                          +-- 10 nF (C2/C3) -- GND, ADS1115 AINx
 *                                                                              (wrist AIN0, finger AIN2)
 * The conversion of this series-sense network is in eda_frontend.h (EDA_TOPOLOGY_SERIES_SENSE). The earlier
 * provisional placement (330k on the EXC side, 100k on the RET side) is superseded; the switching rules below do not
 * depend on the resistor placement.
 * A channel is EXCITED when its RET pin drives LOW and then its EXC pin drives HIGH. Every other state is IDLE: all
 * EXC and RET pins are high-impedance inputs (no internal pull-up / pull-down), output latches LOW.
 *
 * Invariants (each one is checked on every GPIO operation by the host test's simulated GPIO):
 *   1. Startup, reset of this module, any fault and every idle request leave all four pins high-impedance.
 *   2. At most one channel is excited; wrist and finger are never driven together.
 *   3. Break before make: switching channel first makes BOTH EXC pins high-impedance, then both RET pins, and only
 *      then drives the new channel.
 *   4. No opposite-polarity drive: a RET pin is only ever driven LOW; an EXC pin is only driven HIGH while its own
 *      RET pin is already driven LOW (so the node never sees EXC low / RET high).
 *   5. Nothing is driven unless the caller has set `permitted` (compile-time confirmation AND the runtime power
 *      interlock, power_safety.h) and no fault is latched.
 *   6. A GPIO error or a read-back mismatch after driving (pad level not what was driven: short, wrong pin, damaged
 *      pin) latches a fault and returns to idle; the fault stays until edx_init() (device reset).
 *   7. Conversions are valid only if they STARTED at least settle_us after the current excitation state began and
 *      the excitation did not change since (generation counter): the 10 nF input capacitor and the electrode
 *      interface need time to settle after a switch (PROVISIONAL minimum 30 ms: assembly manual
 *      "wait 30 ms"; settling analysis in the P1 integration document, marginal for +20 % capacitance at 2.2 MOhm).
 *
 * Scope: these invariants hold for the firmware's own commands. They cannot de-energise the electrodes if the MCU
 * hangs with a channel excited (the task watchdog then resets the chip, which returns the pins to their reset state),
 * if a pin is damaged, or during reset / boot / flashing before this code runs. The physical circuit must limit the
 * electrode current on its own (series resistors) and its reset-state behaviour must be measured (hardware
 * validation guide, P1 section). Continuous wrist excitation is the normal monitoring state (as on the DevKit,
 * whose fixed divider is always energised).
 */
#ifndef AURALIS_EDA_EXCITATION_H
#define AURALIS_EDA_EXCITATION_H

#include <stdint.h>
#include <string.h>

#define EDX_SETTLE_US_DEFAULT 30000   /* PROVISIONAL: assembly manual P1 "wait 30 ms" (10 nF node) */

typedef enum { EDX_IDLE = 0, EDX_WRIST = 1, EDX_FINGER = 2 } edx_channel;
static const char *const EDX_CHANNEL_NAMES[3] = { "idle", "wrist", "finger" };

typedef enum { EDX_FAULT_NONE = 0, EDX_FAULT_GPIO, EDX_FAULT_READBACK, EDX_FAULT_NOT_PERMITTED } edx_fault;
static const char *const EDX_FAULT_NAMES[4] = { "none", "gpio_error", "readback_mismatch", "not_permitted" };

typedef struct {
    int (*set_latch)(int pin, int level);   /* output latch; no effect on the pad while the pin is an input. 0 = ok */
    int (*drive)(int pin);                  /* enable the output driver (pad follows the latch). 0 = ok             */
    int (*release)(int pin);                /* high-impedance input, no pulls. 0 = ok                               */
    int (*read_pad)(int pin);               /* pad level 0 / 1, or -1 if it cannot be read                          */
} edx_hal;

typedef struct { int exc, ret; } edx_pins;

typedef struct {
    const edx_hal *hal;                     /* NULL until edx_init(): nothing is ever touched                       */
    edx_pins pin[3];                        /* index EDX_WRIST / EDX_FINGER; pin < 0 = channel not available         */
    int64_t settle_us;
    uint8_t permitted;                      /* set by the caller every service; 0 forces idle                        */
    edx_channel active;                     /* the channel currently excited (EDX_IDLE = none)                       */
    uint32_t generation;                    /* changes with every change of the excited state                        */
    int64_t settled_at_us;                  /* conversions started at or after this time see a settled node          */
    edx_fault fault; int fault_rc;          /* latched until edx_init()                                              */
    uint32_t selects, idles, refused, discarded;
} edx_state;

static inline void edx__fault(edx_state *e, edx_fault f, int rc) {
    if (e->fault == EDX_FAULT_NONE) { e->fault = f; e->fault_rc = rc; }
}

/* Every pin high-impedance, EXC pins first (break), latches LOW. Returns the first error code (0 = ok). */
static inline int edx__release_all(edx_state *e) {
    const edx_hal *h = e->hal; int rc = 0, r;
    for (int c = 1; c <= 2; c++) if (e->pin[c].exc >= 0) {
        r = h->release(e->pin[c].exc); if (r && !rc) rc = r;
        r = h->set_latch(e->pin[c].exc, 0); if (r && !rc) rc = r;
    }
    for (int c = 1; c <= 2; c++) if (e->pin[c].ret >= 0) {
        r = h->release(e->pin[c].ret); if (r && !rc) rc = r;
        r = h->set_latch(e->pin[c].ret, 0); if (r && !rc) rc = r;
    }
    return rc;
}

/* Boot: all pins high-impedance. A channel with a missing pin is unavailable. */
static inline void edx_init(edx_state *e, const edx_hal *hal, edx_pins wrist, edx_pins finger, int64_t settle_us) {
    memset(e, 0, sizeof *e);
    e->hal = hal; e->pin[EDX_WRIST] = wrist; e->pin[EDX_FINGER] = finger;
    e->pin[EDX_IDLE].exc = e->pin[EDX_IDLE].ret = -1;
    e->settle_us = settle_us;
    int rc = edx__release_all(e);
    if (rc) edx__fault(e, EDX_FAULT_GPIO, rc);
}

/* Return to idle (idempotent; also re-asserts high impedance on every pin). */
static inline void edx_idle(edx_state *e, int64_t now_us) {
    if (!e->hal) return;
    int was = e->active != EDX_IDLE;
    int rc = edx__release_all(e);
    e->active = EDX_IDLE;
    if (was) { e->generation++; e->idles++; e->settled_at_us = now_us + e->settle_us; }
    if (rc) edx__fault(e, EDX_FAULT_GPIO, rc);
}

static inline int edx_available(const edx_state *e, edx_channel c) {
    return (c == EDX_WRIST || c == EDX_FINGER) && e->pin[c].exc >= 0 && e->pin[c].ret >= 0;
}

/* Excite channel c (break before make). Returns 1 if c is excited afterwards. Refusal or failure leaves idle. */
static inline int edx_select(edx_state *e, edx_channel c, int64_t now_us) {
    if (!e->hal) return 0;
    if (c == EDX_IDLE) { edx_idle(e, now_us); return 0; }
    if (!e->permitted || e->fault != EDX_FAULT_NONE || !edx_available(e, c)) {
        e->refused++;
        edx_idle(e, now_us);
        return 0;
    }
    if (e->active == c) return 1;
    edx_idle(e, now_us);                                  /* break: every pin high-impedance first */
    if (e->fault != EDX_FAULT_NONE) return 0;
    const edx_hal *h = e->hal; const edx_pins p = e->pin[c]; int rc;
    if ((rc = h->set_latch(p.ret, 0)) || (rc = h->drive(p.ret))) {                  /* make: RET low first */
        edx__fault(e, EDX_FAULT_GPIO, rc); edx_idle(e, now_us); return 0;
    }
    if ((rc = h->set_latch(p.exc, 1)) || (rc = h->drive(p.exc))) {                  /* then EXC high */
        edx__fault(e, EDX_FAULT_GPIO, rc); edx_idle(e, now_us); return 0;
    }
    if (h->read_pad(p.ret) != 0 || h->read_pad(p.exc) != 1) {                      /* pads must follow */
        edx__fault(e, EDX_FAULT_READBACK, 0); edx_idle(e, now_us); return 0;
    }
    e->active = c; e->generation++; e->selects++;
    e->settled_at_us = now_us + e->settle_us;
    return 1;
}

/* A conversion that started at t_start_us with generation gen on channel c is usable. */
static inline int edx_conversion_valid(const edx_state *e, edx_channel c, uint32_t gen, int64_t t_start_us) {
    return e->fault == EDX_FAULT_NONE && e->active == c && c != EDX_IDLE && gen == e->generation &&
           t_start_us >= e->settled_at_us;
}

/* The node of channel c is excited and settled now (a conversion started now would be valid). */
static inline int edx_node_ready(const edx_state *e, edx_channel c, int64_t now_us) {
    return e->fault == EDX_FAULT_NONE && e->active == c && c != EDX_IDLE && now_us >= e->settled_at_us;
}

/* ADS1115 channel to convert next on the switched board (-1 = nothing now). Priority: the ratiometric reference
   (AIN3, once per frame), the NTC (AIN1, when due and the reference is known), then the excited, settled wrist node
   (AIN0). While the node settles no node conversion is started: a conversion is never counted early. */
static inline int edx_next_ads_channel(int need_supply, int need_temp, int supply_known, int node_ready) {
    if (need_supply) return 3;
    if (need_temp && supply_known) return 1;
    return node_ready ? 0 : -1;
}

/* Auxiliary finger EDA sample (diagnostic and research interface; never a model input, never substituted for the
   wrist channel). Present in the interface; acquisition is disabled in this firmware (acquisition budget: see
   documentation/system-architecture/perfboard-rev-c-hardware-integration.md). */
typedef struct {
    uint8_t channel;          /* EDX_FINGER                                                      */
    uint8_t valid;            /* 1 only for a complete, settled, in-range measurement             */
    int64_t t_us;             /* host time of the measurement end                                */
    float conductance_us;     /* NAN when not valid                                              */
    uint32_t invalid;         /* EDA_INVALID_* bits (eda_frontend.h)                             */
} eda_aux_sample;

#endif /* AURALIS_EDA_EXCITATION_H */
