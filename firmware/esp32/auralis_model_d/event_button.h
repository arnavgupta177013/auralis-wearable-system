/*
 * event_button.h - debounced event button of the Rev C perfboard (GPIO9, input, active LOW assumed: the XIAO BOOT
 * button and the strapping pull-up make GPIO9 HIGH at rest - confirm on the assembled board). Plain C99.
 *
 * The button only produces timestamped events. Its meaning (marker, dismissal, recalibration) has not been agreed,
 * so this module has NO path to a command: it cannot dismiss an alert, start a calibration, clear a latch or enable
 * an output. Future command use must go through the existing alert / recalibration interfaces.
 *
 *   - Debounce: a level must be stable for EB_DEBOUNCE_MS before it is accepted.
 *   - Edge semantics: one PRESS event on the accepted HIGH -> LOW change; one RELEASE event on LOW -> HIGH.
 *   - Boot: GPIO9 LOW at reset selects the ROM download mode. If the button reads pressed when this module starts,
 *     it is ignored until it has been released (no event for a press that began before or during boot).
 *   - Held / stuck: pressed for more than EB_STUCK_MS raises `stuck` (reported) and no further event is produced
 *     until a release.
 *   - Bounded: at most EB_QUEUE events are queued; further events are counted as dropped, never block.
 */
#ifndef AURALIS_EVENT_BUTTON_H
#define AURALIS_EVENT_BUTTON_H

#include <stdint.h>
#include <string.h>

#define EB_DEBOUNCE_MS 30u
#define EB_STUCK_MS    10000u
#define EB_QUEUE       8

typedef enum { EB_PRESS = 1, EB_RELEASE = 2 } eb_kind;
typedef struct { uint8_t kind; uint32_t t_ms; uint32_t seq; } eb_event;

typedef struct {
    uint8_t stable_pressed, candidate, ignore_until_release, stuck, started;
    uint32_t candidate_since_ms, pressed_since_ms;
    eb_event q[EB_QUEUE]; uint8_t q_head, q_n;
    uint32_t seq, presses, dropped, stuck_events;
} event_button;

static inline void eb_init(event_button *b) { memset(b, 0, sizeof *b); }

static inline void eb__push(event_button *b, uint8_t kind, uint32_t t) {
    if (b->q_n >= EB_QUEUE) { b->dropped++; return; }
    eb_event *e = &b->q[(b->q_head + b->q_n) % EB_QUEUE];
    e->kind = kind; e->t_ms = t; e->seq = b->seq++; b->q_n++;
}

/* One sample of the pin: pressed = 1 when the button is pressed (level already translated by the caller). */
static inline void eb_sample(event_button *b, int pressed, uint32_t now_ms) {
    uint8_t p = (uint8_t)(pressed != 0);
    if (!b->started) {
        b->started = 1; b->stable_pressed = p; b->candidate = p; b->candidate_since_ms = now_ms;
        b->ignore_until_release = p; if (p) b->pressed_since_ms = now_ms;
        return;
    }
    if (p != b->candidate) { b->candidate = p; b->candidate_since_ms = now_ms; }
    if (b->candidate != b->stable_pressed && (uint32_t)(now_ms - b->candidate_since_ms) >= EB_DEBOUNCE_MS) {
        b->stable_pressed = b->candidate;
        if (b->stable_pressed) {
            b->pressed_since_ms = now_ms;
            if (!b->ignore_until_release) { b->presses++; eb__push(b, EB_PRESS, now_ms); }
        } else {
            if (!b->ignore_until_release && !b->stuck) eb__push(b, EB_RELEASE, now_ms);
            b->ignore_until_release = 0; b->stuck = 0;
        }
    }
    if (b->stable_pressed && !b->stuck && (uint32_t)(now_ms - b->pressed_since_ms) >= EB_STUCK_MS) {
        b->stuck = 1; b->stuck_events++;
    }
}

/* Take the oldest event. Returns 1 if one was taken. */
static inline int eb_pop(event_button *b, eb_event *out) {
    if (!b->q_n) return 0;
    *out = b->q[b->q_head]; b->q_head = (uint8_t)((b->q_head + 1) % EB_QUEUE); b->q_n--;
    return 1;
}

#endif /* AURALIS_EVENT_BUTTON_H */
