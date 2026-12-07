/*
 * ppg_integrity.h - PPG acquisition-integrity safeguard: is there evidence of a pulsatile signal above the sensor's own
 * broadband noise floor? Plain C99, no Arduino code. Separate from the frozen feature code (auralis_features.h) and from
 * the training-pipeline quality rules, which it does not change.
 *
 * WHY. Every PPG eligibility rule downstream of the contact and saturation checks is scale-invariant: the beat detector's
 * prominence limit is 0.3 x the window's OWN standard deviation, and the interval rules are relative to the window's
 * own median interval. Broadband noise of ANY amplitude, after the 0.7-3.5 Hz band-pass, is a narrow-band random
 * process whose local maxima recur near the band centre; enough of them satisfy the relative interval rule to give
 * ppg_quality >= 0.5 and > 15 "beats" with a plausible-looking heart rate (typically 100-135 bpm). A sensor that reads a
 * steady mid-range level (off the skin, facing a static surface) passes the contact and G1 flat/railed checks, so its
 * noise alone could make windows VALID (documentation/system-architecture/embedded-reliability-and-alert-management.md
 * section 8.4). A plausible heart rate is therefore not evidence of a pulse; absolute signal content is needed.
 *
 * STATISTIC (per block of PPGI_BLOCK_EDA_N EDA periods = 2.5 s, aligned with the 5 s window grid):
 *     ratio = mean(y^2) / ( mean((x[i] - 2 x[i-1] + x[i-2])^2) / 6 )
 *   x: the 64 Hz BVP samples given to the pipeline; y: the same samples after the frozen band-pass (auralis_features.h).
 *   The denominator estimates the variance of broadband (white) noise: the second difference of white noise of variance
 *   s^2 has variance (1 + 4 + 1) s^2, while a pulse waveform (energy below ~10 Hz) contributes almost nothing to it.
 *   The numerator is the power in the pulse band. The ratio is invariant to DC offset and gain.
 *   Under white noise its expected value equals the band-pass noise gain sum(h^2) = 0.0914 (computed from the frozen
 *   filter coefficients; test/reliability_tests.c group "integrity" re-derives it).
 * DECISION (DESIGN-DERIVED, not tuned on any recording or on the failing case):
 *   pulse evidence  <=>  ratio > AURALIS_PPG_PULSE_POWER_RATIO_MIN = 1, i.e. the pulse band carries more power than the
 *   whole broadband noise floor. This is ~11 x the white-noise expectation. A block with no broadband noise at all
 *   (constant or piecewise-linear input: not a physical measurement) or without pulse-band power fails.
 *   Characterisation (test/reliability_tests.c "integrity"; synthetic, NOT validation): white noise at 64 Hz and
 *   quantised white noise through ppg_frontend.h at 76-124 sps stay below 0.61 in every block; pulses with amplitude
 *   >= 5 x the noise SD exceed it in every block; between ~2 and ~3 x some blocks fail (the frozen heart-rate estimate
 *   is already biased there). Real MAX30100 noise floors and pulse amplitudes are NOT measured: bench procedure R8.
 * USE. A failed block is an acquisition event (like PPG contact loss): windows ending within the PPG event horizon
 *   (settle + 30 s) are withheld with AURALIS_R_PPG_NO_PULSE_EVIDENCE, and the reliability layer reports signal loss
 *   from the failing block on. A block with fewer than half its samples is not evaluated (the stale, discontinuity and
 *   insufficient-data rules already withhold those periods; a block never spans a filter reset).
 * LIMITS. Not every off-skin waveform is broadband: ambient-light changes, motion of the sensor against a surface, mains
 *   flicker aliased into the pulse band or a slowly drifting level can put power into the pulse band and pass this
 *   check. Software cannot prove a physiological origin; R8 bench tests decide what the hardware actually produces.
 */
#ifndef AURALIS_PPG_INTEGRITY_H
#define AURALIS_PPG_INTEGRITY_H

#include <stdint.h>
#include <string.h>

#define PPGI_BLOCK_EDA_N                  10       /* 2.5 s at 4 Hz: two blocks per 5 s window step                 */
#define PPGI_BLOCK_BVP_N                  160      /* nominal 64 Hz samples per block                               */
#define PPGI_BLOCK_MIN_N                  (PPGI_BLOCK_BVP_N / 2)   /* fewer: block not evaluated                  */
#define AURALIS_PPG_PULSE_POWER_RATIO_MIN 1.0      /* pulse-band power / broadband noise variance (DESIGN-DERIVED)   */

typedef enum { PPGI_NONE = 0, PPGI_PASS, PPGI_FAIL } ppgi_verdict;

typedef struct {
    double sy, sd;              /* current block: sum y^2, sum (second difference)^2                         */
    uint32_t ny, nd;
    double x1, x2; int nx;      /* last two inputs of the current continuous segment                           */
    int64_t last_fail_us;       /* end of the most recent failed block (host time), INT64_MIN = never           */
    ppgi_verdict last;          /* verdict of the most recent evaluated block                                  */
    float last_ratio;           /* its ratio (diagnostic; 0 when undefined)                                    */
    float ratio_min, ratio_max; /* over all evaluated blocks since init (diagnostic, bench procedure R8)       */
    unsigned long blocks_pass, blocks_fail, blocks_unevaluated;
} ppg_integrity;

static inline void ppgi_init(ppg_integrity *p) {
    memset(p, 0, sizeof *p);
    p->last_fail_us = INT64_MIN;
}

/* Filter restart (discontinuity, invalid sample): the current block restarts too, so no block spans a reset. */
static inline void ppgi_reset_segment(ppg_integrity *p) {
    p->sy = p->sd = 0.0; p->ny = p->nd = 0; p->nx = 0;
}

/* One valid 64 Hz sample: x as given to the band-pass, y its band-pass output. */
static inline void ppgi_push(ppg_integrity *p, float x, float y) {
    double xd = (double)x;
    p->sy += (double)y * (double)y; p->ny++;
    if (p->nx >= 2) { double d = xd - 2.0 * p->x1 + p->x2; p->sd += d * d; p->nd++; }
    p->x2 = p->x1; p->x1 = xd; if (p->nx < 2) p->nx++;
}

/* Pure decision on block sums (unit-tested on its boundaries). */
static inline int ppgi_block_has_pulse(double sy, uint32_t ny, double sd, uint32_t nd) {
    if (ny == 0 || nd == 0 || !(sd > 0.0) || !(sy > 0.0)) return 0;
    return sy * 6.0 * (double)nd > AURALIS_PPG_PULSE_POWER_RATIO_MIN * sd * (double)ny;
}

/* Close the current block at host time t_us (call every PPGI_BLOCK_EDA_N EDA periods). Returns the verdict. */
static inline ppgi_verdict ppgi_close_block(ppg_integrity *p, int64_t t_us) {
    ppgi_verdict v;
    if (p->ny < PPGI_BLOCK_MIN_N) { v = PPGI_NONE; p->blocks_unevaluated++; }
    else {
        p->last_ratio = (p->nd && p->sd > 0.0) ? (float)((p->sy / p->ny) / (p->sd / (6.0 * p->nd))) : 0.0f;
        if (p->blocks_pass + p->blocks_fail == 0 || p->last_ratio < p->ratio_min) p->ratio_min = p->last_ratio;
        if (p->blocks_pass + p->blocks_fail == 0 || p->last_ratio > p->ratio_max) p->ratio_max = p->last_ratio;
        if (ppgi_block_has_pulse(p->sy, p->ny, p->sd, p->nd)) { v = PPGI_PASS; p->blocks_pass++; }
        else { v = PPGI_FAIL; p->blocks_fail++; p->last_fail_us = t_us; }
        p->last = v;
    }
    p->sy = p->sd = 0.0; p->ny = p->nd = 0;    /* the segment history (x1, x2) continues into the next block */
    return v;
}

/* Most recent evaluated block failed: the acquisition currently shows no pulse evidence. */
static inline int ppgi_failing(const ppg_integrity *p) { return p->last == PPGI_FAIL; }

#endif /* AURALIS_PPG_INTEGRITY_H */
