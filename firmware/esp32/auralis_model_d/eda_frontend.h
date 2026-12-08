/*
 * eda_frontend.h - one 4 Hz EDA sample (uS) from the ADS1115 conversions of one 250 ms frame, with integrity checks.
 * Plain C99, no Arduino code, no I2C (the sketch does the Wire transfers and feeds codes in).
 *
 * Circuit (analog_front_end.h; values from the v0.3 schematic): 3V3 -- 330 kOhm -- AIN0 -- electrode ~ skin ~
 * electrode -- GND, read ratiometrically against AIN3 = 3V3 at PGA +-4.096 V. Per frame: one supply conversion and
 * ~25 node conversions spread over 250 ms; their mean is a 250 ms boxcar (12.5 cycles of 50 Hz hum).
 * Output unit: microsiemens at 4 Hz, the model's training unit (feature_spec.json).
 *
 * VALIDATION STATUS: the nonlinear divider conversion G = (Vs - V0) / (R_series * V0) is arithmetic from the schematic
 * and is unit-tested on synthetic codes only. It is NOT validated on the built board: a bench test with known
 * resistors (e.g. 100 kOhm - 10 MOhm across the electrode leads) must confirm it, including the ADS1115 input-
 * impedance offset that the zero step removes.
 *
 * Invalid-sample rules (integrity, not physiology):
 *   NO_SUPPLY         no supply conversion in this frame (ratiometric reading impossible)
 *   FEW_CONVERSIONS   fewer than min_node_conversions node conversions (I2C errors; the boxcar no longer averages hum)
 *   ADC_RAIL          a node or supply code at the ADC limit (input beyond the PGA range)
 *   OUT_OF_RANGE      node voltage not strictly between 0 and the supply (open circuit or wiring fault)
 *   NO_CONTACT        conductance above the zero level < contact_min_us (= src/features.py EDA_MIN_US, 0.05 uS)
 *   SHORTED           conductance above the zero level > max_us (= src/predict.py EDA_US_MAX, 100 uS); switched
 *                     topology: also a computed skin resistance <= 0 (short, or noise at the high-conductance end)
 *   CONFIG            resistor configuration not usable (non-finite or non-positive R_upper, negative R_lower)
 * I2C errors are counted per frame; they invalidate the frame only through FEW_CONVERSIONS / NO_SUPPLY.
 *
 * Two topologies, one output unit (uS of skin conductance, the frozen model's input unit):
 *   fixed divider (DevKit, r_lower_ohm == 0): exactly the arithmetic above, unchanged.
 *   switched Rev C (r_lower_ohm > 0, PROVISIONAL): EXC (= reference) -- R_upper -- node -- skin -- R_lower -- RET (= 0 V)
 *     The divider equation gives the low-side network conductance G_net = 1 / ((R_skin + R_lower) || R_adc), the
 *     same raw_us quantity as on the DevKit. The zero step (electrodes open) measures G_adc (ADS1115 input loading),
 *     so G_branch = raw_us - zero_us = 1 / (R_skin + R_lower), R_skin = 1/G_branch - R_lower, G_skin = 1/R_skin.
 *     With negligible ADC loading this is R_skin = R_upper * V_node / (V_ref - V_node) - R_lower. The equation reported
 *     in the Rev C document, R_upper * (V_ref - V_node) / V_node - R_lower, has the ratio inverted for this placement
 *     (it holds only if the ADC node sat between the unknown and an R_upper returned to 0 V); the host tests show the
 *     difference numerically. The node placement must be confirmed on the assembled board. Assumptions (unverified until the bench test): EXC high = V_ref (AIN3), RET low = 0 V, resistors at
 *     the configured (measured) values, node settled. Dynamic range: G_branch cannot exceed 1/R_lower (10 uS for
 *     100 kOhm), so high skin conductance is compressed; see the Rev C integration document for the resolution.
 *     Invalid results (branch <= 0: open; R_skin <= 0: short; non-finite) are flagged, never clamped.
 */
#ifndef AURALIS_EDA_FRONTEND_H
#define AURALIS_EDA_FRONTEND_H

#include <stdint.h>
#include <math.h>
#include "analog_front_end.h"
#include "signal_quality_checks.h"

enum {
    EDA_INVALID_NO_SUPPLY       = 1u << 0,
    EDA_INVALID_FEW_CONVERSIONS = 1u << 1,
    EDA_INVALID_ADC_RAIL        = 1u << 2,
    EDA_INVALID_OUT_OF_RANGE    = 1u << 3,
    EDA_INVALID_NO_CONTACT      = 1u << 4,
    EDA_INVALID_SHORTED         = 1u << 5,
    EDA_INVALID_CONFIG          = 1u << 6
};

#define EDA_ADS_CODE_MAX   32767
#define EDA_ADS_CODE_MIN  (-32768)

typedef struct {
    float r_series_ohm;          /* schematic: 330 kOhm (Rev C: R_upper)                                  */
    float r_lower_ohm;           /* 0 = fixed divider (DevKit); Rev C: R_lower 100 kOhm (provisional)      */
    float zero_us;               /* reading with the electrodes off the skin (sketch zero step)           */
    float contact_min_us;        /* below this above zero: no skin contact (features.py EDA_MIN_US)       */
    float max_us;                /* above this above zero: shorted electrodes (predict.py EDA_US_MAX)     */
    int   min_node_conversions;  /* >= 75 % of the ~25 node conversions a 250 ms frame normally holds      */
} eda_fe_config;

static inline void eda_fe_default_config(eda_fe_config *c) {
    c->r_series_ohm = 330000.0f; c->r_lower_ohm = 0.0f; c->zero_us = 0.0f;
    c->contact_min_us = (float)AURALIS_EDA_MIN_US; c->max_us = (float)AURALIS_EDA_US_MAX;
    c->min_node_conversions = 19;
}

typedef struct {
    int32_t node_sum; int n_node; int16_t supply_code; int have_supply; int rail; int errors;
} eda_frame;

typedef struct {
    float conductance_us;   /* uS above the zero level, fed to the model; NAN when invalid               */
    float raw_us;           /* divider conductance before the zero subtraction (diagnostic; may be NAN)   */
    uint32_t invalid;       /* EDA_INVALID_* bits; 0 = valid                                              */
} eda_sample;

static inline void eda_frame_reset(eda_frame *f) {
    f->node_sum = 0; f->n_node = 0; f->supply_code = 0; f->have_supply = 0; f->rail = 0; f->errors = 0;
}
static inline void eda_frame_add_supply_code(eda_frame *f, int16_t code) {
    f->supply_code = code; f->have_supply = 1;
    if (code >= EDA_ADS_CODE_MAX || code <= EDA_ADS_CODE_MIN) f->rail = 1;
}
static inline void eda_frame_add_node_code(eda_frame *f, int16_t code) {
    f->node_sum += code; f->n_node++;
    if (code >= EDA_ADS_CODE_MAX || code <= EDA_ADS_CODE_MIN) f->rail = 1;
}
static inline void eda_frame_add_error(eda_frame *f) { f->errors++; }

/* Skin conductance (uS) from the zero-corrected branch conductance g_branch_us = 1/(R_skin + R_lower) (switched topology).
   Returns NAN and sets *invalid bits when no physical skin conductance follows. */
static inline float eda_switched_skin_us(float g_branch_us, float r_lower_ohm, uint32_t *invalid) {
    if (!isfinite(g_branch_us)) { *invalid |= EDA_INVALID_OUT_OF_RANGE; return NAN; }
    if (!(g_branch_us > 0.0f)) { *invalid |= EDA_INVALID_NO_CONTACT; return NAN; }      /* open: no skin path      */
    double r_skin = 1.0e6 / (double)g_branch_us - (double)r_lower_ohm;
    if (!(r_skin > 0.0) || !isfinite(r_skin)) { *invalid |= EDA_INVALID_SHORTED; return NAN; }
    return (float)(1.0e6 / r_skin);
}

static inline int eda_fe_config_valid(const eda_fe_config *c) {
    return isfinite(c->r_series_ohm) && c->r_series_ohm > 0.0f && isfinite(c->r_lower_ohm) && c->r_lower_ohm >= 0.0f;
}

static inline eda_sample eda_frame_finish(const eda_frame *f, const eda_fe_config *c) {
    eda_sample s; s.invalid = 0; s.raw_us = NAN; s.conductance_us = NAN;
    if (!eda_fe_config_valid(c)) { s.invalid |= EDA_INVALID_CONFIG; return s; }
    if (!f->have_supply || f->supply_code <= 0) s.invalid |= EDA_INVALID_NO_SUPPLY;
    if (f->n_node < c->min_node_conversions || f->n_node <= 0) s.invalid |= EDA_INVALID_FEW_CONVERSIONS;
    if (f->rail) s.invalid |= EDA_INVALID_ADC_RAIL;
    if (f->have_supply && f->n_node > 0) {
        float v0 = (float)((double)f->node_sum / (double)f->n_node) * AFE_ADS_LSB_V;
        float vs = (float)f->supply_code * AFE_ADS_LSB_V;
        s.raw_us = afe_conductance_uS(v0, vs, c->r_series_ohm);
        if (isnan(s.raw_us)) s.invalid |= EDA_INVALID_OUT_OF_RANGE;
        else {
            float g = s.raw_us - c->zero_us;
            uint32_t topo = 0;
            if (c->r_lower_ohm > 0.0f) g = eda_switched_skin_us(g, c->r_lower_ohm, &topo);   /* Rev C only */
            s.invalid |= topo;
            if (!topo) {
                if ((double)g < (double)c->contact_min_us) s.invalid |= EDA_INVALID_NO_CONTACT;
                if ((double)g > (double)c->max_us) s.invalid |= EDA_INVALID_SHORTED;
            }
            if (!s.invalid) s.conductance_us = g;
        }
    }
    return s;
}

#endif /* AURALIS_EDA_FRONTEND_H */
