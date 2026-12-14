/*
 * status_indicator.h - status LED indication of the as-built P4 perfboard (GPIO2, active HIGH; only when
 * AURALIS_P4_AS_BUILT_STATUS_LED_CONFIRMED). On that board the interlock is always active in normal builds (no battery
 * divider), so POWER_INHIBIT is the pattern a normal build shows.
 * Plain C99, no Arduino code; the sketch writes the returned level. Host tests: test/perfboard_tests.c, group "io".
 *
 * Five fixed patterns, priority from top to bottom (period / on time in ms):
 *   POWER_INHIBIT   USB present, battery low, unknown or not fitted: interlock 2000 / 100   (short blink, slow)
 *   FAULT           sensor fault, latched fault, excitation or actuator fault  250 / 125  (fast blink)
 *   STARTUP         startup / zero step                                        on
 *   CALIBRATION     calibration required, calibrating, rejected, warm-up      1000 / 500
 *   READY           monitoring_ready                                          4000 / 50   (heartbeat)
 *   DEGRADED        degraded_signal / recovery                                 500 / 250
 * The LED never reflects the alert or the motor permission (it is an indication of device state only), and its
 * level is a pure function of the state and the time: nothing blocks, nothing is animated.
 * GPIO21 is the ROM boot-log UART TX: the LED may flicker during reset and boot before this code runs.
 */
#ifndef AURALIS_STATUS_INDICATOR_H
#define AURALIS_STATUS_INDICATOR_H

#include <stdint.h>

typedef enum { SI_OFF = 0, SI_POWER_INHIBIT, SI_FAULT, SI_STARTUP, SI_CALIBRATION, SI_READY, SI_DEGRADED, SI_COUNT } si_pattern;
static const char *const SI_PATTERN_NAMES[SI_COUNT] = { "off", "power_inhibit", "fault", "startup", "calibration",
                                                        "ready", "degraded" };

/* rel_state values are passed as int to keep this header independent (reliability_manager.h order). */
static inline si_pattern si_select(int power_inhibit, int fault, int rel_state) {
    if (power_inhibit) return SI_POWER_INHIBIT;
    if (fault) return SI_FAULT;
    switch (rel_state) {
    case 0: return SI_STARTUP;                                   /* REL_STARTUP                                 */
    case 1: case 2: case 3: case 4: return SI_CALIBRATION;       /* cal required, calibrating, rejected, warmup */
    case 5: return SI_READY;                                     /* monitoring_ready                            */
    case 6: case 8: return SI_DEGRADED;                          /* degraded_signal, recovery                   */
    default: return SI_FAULT;                                    /* sensor_fault, latched_fault, unknown        */
    }
}

static inline int si_level(si_pattern p, uint32_t now_ms) {
    uint32_t period, on;
    switch (p) {
    case SI_POWER_INHIBIT: period = 2000u; on = 100u; break;
    case SI_FAULT:         period = 250u;  on = 125u; break;
    case SI_STARTUP:       return 1;
    case SI_CALIBRATION:   period = 1000u; on = 500u; break;
    case SI_READY:         period = 4000u; on = 50u;  break;
    case SI_DEGRADED:      period = 500u;  on = 250u; break;
    default:               return 0;
    }
    return (now_ms % period) < on;
}

#endif /* AURALIS_STATUS_INDICATOR_H */
