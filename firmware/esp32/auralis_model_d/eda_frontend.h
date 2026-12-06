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
 *   SHORTED           conductance above the zero level > max_us (= src/predict.py EDA_US_MAX, 100 uS)
 * I2C errors are counted per frame; they invalidate the frame only through FEW_CONVERSIONS / NO_SUPPLY.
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
    EDA_INVALID_SHORTED         = 1u << 5
};

#define EDA_ADS_CODE_MAX   32767
#define EDA_ADS_CODE_MIN  (-32768)

typedef struct {
    float r_series_ohm;          /* schematic: 330 kOhm                                                   */
    float zero_us;               /* reading with the electrodes off the skin (sketch zero step)           */
    float contact_min_us;        /* below this above zero: no skin contact (features.py EDA_MIN_US)       */
    float max_us;                /* above this above zero: shorted electrodes (predict.py EDA_US_MAX)     */
    int   min_node_conversions;  /* >= 75 % of the ~25 node conversions a 250 ms frame normally holds      */
} eda_fe_config;

static inline void eda_fe_default_config(eda_fe_config *c) {
    c->r_series_ohm = 330000.0f; c->zero_us = 0.0f;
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

static inline eda_sample eda_frame_finish(const eda_frame *f, const eda_fe_config *c) {
    eda_sample s; s.invalid = 0; s.raw_us = NAN; s.conductance_us = NAN;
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
            if ((double)g < (double)c->contact_min_us) s.invalid |= EDA_INVALID_NO_CONTACT;
            if ((double)g > (double)c->max_us) s.invalid |= EDA_INVALID_SHORTED;
            if (!s.invalid) s.conductance_us = g;
        }
    }
    return s;
}

#endif /* AURALIS_EDA_FRONTEND_H */
