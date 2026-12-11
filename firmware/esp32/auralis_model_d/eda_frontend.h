/*
 * eda_frontend.h - one 4 Hz EDA sample (uS) from the ADS1115 conversions of one 250 ms frame, with integrity checks.
 * Plain C99, no Arduino code, no I2C (the sketch does the Wire transfers and feeds codes in).
 *
 * Per frame: one reference (supply) conversion on AIN3 and ~25 node conversions spread over 250 ms; their mean is a
 * 250 ms boxcar (12.5 cycles of 50 Hz hum). Readings are ratiometric against AIN3 = 3V3 at PGA +-4.096 V.
 * Output unit: microsiemens of skin conductance at 4 Hz, the frozen model's training unit (feature_spec.json).
 *
 * Two topologies, one output unit:
 *
 *   EDA_TOPOLOGY_FIXED_DIVIDER (ESP32 DevKit breadboard v0.3; generic XIAO compile profile)
 *     3V3 -- R_series 330 kOhm -- AIN0 -- electrode ~ skin ~ electrode -- GND.
 *     raw_us = G = (Vs - V0) / (R_series * V0) (analog_front_end.h); conductance_us = raw_us - zero_us, where zero_us is
 *     the reading with the electrodes open (it removes the ADS1115 input-impedance loading). Unchanged arithmetic
 *     (bit-exact host test).
 *
 *   EDA_TOPOLOGY_SERIES_SENSE (XIAO ESP32-C3 perfboard P1; assembly manual rev P1, 11 Dec 2026, wrist channel):
 *     EXC (GPIO3, driven to 3V3) -- R_exc 100 kOhm (R3) -- E1 ~ skin ~ E2 = NODE (AIN0, 10 nF to GND)
 *                                                                        -- R_sense 330 kOhm (R4) -- RET (GPIO4, 0 V)
 *     The node sits BETWEEN the skin and the sense resistor. One series current I = V_node / R_sense flows through
 *     R_exc and the skin, so  V_ref - V_node = I * (R_exc + R_skin)  and
 *         R_skin = R_sense * (V_ref - V_node) / V_node - R_exc,      G_uS = 1e6 / R_skin.
 *     (Independent derivation; it agrees with the assembly manual's equation.) This REPLACES the superseded
 *     provisional "Rev C" assumption of this file (EXC -- 330k -- node -- skin -- 100k -- RET), whose equation
 *     R_skin = R_upper * V/(V_ref - V) - R_lower is wrong for the documented P1 design topology.
 *     Assumptions, each to be checked on the bench (hardware validation guide, P1 EDA procedures):
 *       - V_ref (AIN3) equals the EXC high level: GPIO3 drives 3V3 with negligible drop at <= 7.7 uA, and AIN3 is wired
 *         to the same 3V3 net (manual step P03). A difference shows as a gain error, not as an offset.
 *       - RET is at 0 V: GPIO4 low with negligible offset at <= 7.7 uA. The residual is measured by the zero step
 *         (electrodes open: V_node = RET level + ADC offset) and subtracted as node_offset_v.
 *       - r_sense_ohm and r_exc_ohm are the EFFECTIVE values: the ADS1115 input impedance appears in parallel with R4
 *         while AIN0 is sampled (datasheet order of several MOhm), which the zero step cannot see (open electrodes give
 *         V_node = 0 with or without the loading). Nominal 330k / 100k are configured until a known-resistor bench
 *         calibration provides measured effective values.
 *       - The node has settled (30 ms provisional settle, eda_excitation.h; analysis in the P1 integration document).
 *     Range: node 0 V (open) ... V_ref * R_sense / (R_sense + R_exc) = 2.533 V at 3.3 V (short). A node above that
 *     voltage means a negative computed skin resistance (short, offset error or wiring fault) and is flagged SHORTED;
 *     a node at or above V_ref is physically impossible for this network and flagged OUT_OF_RANGE.
 *     Nothing is clamped: every result outside the physical range is flagged and the sample is NAN.
 *
 * VALIDATION STATUS: both conversions are arithmetic from the schematics, unit-tested on synthetic codes only. They
 * are NOT validated on a built board: a bench test with known resistors across the electrode leads must confirm them.
 *
 * Invalid-sample rules (integrity, not physiology):
 *   NO_SUPPLY         no reference conversion in this frame (ratiometric reading impossible); series-sense: reference
 *                     outside [ref_min_v, ref_max_v] (3V3 rail not plausible) or non-finite
 *   FEW_CONVERSIONS   fewer than min_node_conversions node conversions (I2C errors, excitation settling)
 *   ADC_RAIL          a node or reference code at the ADC limit (input beyond the PGA range)
 *   OUT_OF_RANGE      fixed divider: node voltage not strictly between 0 and the supply; series-sense: node at or above
 *                     the reference, or a non-finite intermediate result
 *   NO_CONTACT        conductance < contact_min_us (= src/features.py EDA_MIN_US, 0.05 uS); series-sense: also a node
 *                     voltage <= 0 after the offset correction (open electrodes)
 *   SHORTED           conductance > max_us (= src/predict.py EDA_US_MAX, 100 uS); series-sense: also a computed skin
 *                     resistance <= 0 (short, or noise / offset at the high-conductance end)
 *   CONFIG            configuration not usable (resistor values, topology, offsets, reference window)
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
    EDA_INVALID_SHORTED         = 1u << 5,
    EDA_INVALID_CONFIG          = 1u << 6
};

enum { EDA_TOPOLOGY_FIXED_DIVIDER = 0, EDA_TOPOLOGY_SERIES_SENSE = 1 };

#define EDA_ADS_CODE_MAX   32767
#define EDA_ADS_CODE_MIN  (-32768)

/* P1 perfboard nominal values (assembly manual rev P1, R3 / R4, 1 % metal film). Replace by the measured effective
   values from the known-resistor bench calibration. */
#define EDA_P1_R_EXC_OHM       100000.0f
#define EDA_P1_R_SENSE_OHM     330000.0f
/* Accepted AIN3 reference (the 3V3 rail through the XIAO regulator): 3.3 V +- ~9 %. Outside it the rail, AIN3 wiring
   or the ADS1115 is not plausible and the ratiometric assumption V_ref = EXC level is not trusted. */
#define EDA_P1_REF_MIN_V       3.0f
#define EDA_P1_REF_MAX_V       3.6f
/* Largest open-electrode node offset the zero step accepts: 2 mV = 16 LSB at +-4.096 V. ADS1115 offset (a few LSB)
   plus GPIO4 low-level offset at microamps are far smaller; a larger value means the electrodes touched something,
   leakage, or a RET fault, and the zero step is repeated instead of subtracting it. */
#define EDA_P1_ZERO_MAX_V      0.002f

typedef struct {
    int   topology;              /* EDA_TOPOLOGY_*                                                         */
    float r_series_ohm;          /* fixed divider: upper resistor 330 kOhm. series-sense: R_sense (R4)      */
    float r_exc_ohm;             /* series-sense: R_exc (R3), EXC to electrode. fixed divider: must be 0    */
    float zero_us;               /* fixed divider: reading with the electrodes open. series-sense: must be 0 */
    float node_offset_v;         /* series-sense: open-electrode node voltage (zero step). fixed: must be 0 */
    float ref_min_v, ref_max_v;  /* series-sense: accepted reference window. fixed divider: unused          */
    float contact_min_us;        /* below this: no skin contact (features.py EDA_MIN_US)                    */
    float max_us;                /* above this: shorted electrodes (predict.py EDA_US_MAX)                  */
    int   min_node_conversions;  /* >= 75 % of the ~25 node conversions a 250 ms frame normally holds        */
} eda_fe_config;

/* Fixed divider (DevKit / generic XIAO): the historical defaults. */
static inline void eda_fe_default_config(eda_fe_config *c) {
    c->topology = EDA_TOPOLOGY_FIXED_DIVIDER;
    c->r_series_ohm = 330000.0f; c->r_exc_ohm = 0.0f; c->zero_us = 0.0f; c->node_offset_v = 0.0f;
    c->ref_min_v = 0.0f; c->ref_max_v = 0.0f;
    c->contact_min_us = (float)AURALIS_EDA_MIN_US; c->max_us = (float)AURALIS_EDA_US_MAX;
    c->min_node_conversions = 19;
}

/* P1 perfboard wrist channel (series-sense), nominal resistors, offset not yet measured. */
static inline void eda_fe_p1_config(eda_fe_config *c) {
    eda_fe_default_config(c);
    c->topology = EDA_TOPOLOGY_SERIES_SENSE;
    c->r_series_ohm = EDA_P1_R_SENSE_OHM; c->r_exc_ohm = EDA_P1_R_EXC_OHM;
    c->ref_min_v = EDA_P1_REF_MIN_V; c->ref_max_v = EDA_P1_REF_MAX_V;
}

typedef struct {
    int32_t node_sum; int n_node; int16_t supply_code; int have_supply; int rail; int errors;
} eda_frame;

typedef struct {
    float conductance_us;   /* skin conductance fed to the model (uS); NAN when invalid                          */
    float raw_us;           /* fixed divider: divider conductance before the zero subtraction; series-sense: the
                               computed skin conductance before the range checks. Diagnostic; may be NAN          */
    float node_v;           /* mean node voltage of the frame (V, before any offset correction); NAN if none      */
    float ref_v;            /* reference (AIN3) voltage of the frame (V); NAN if none                             */
    uint32_t invalid;       /* EDA_INVALID_* bits; 0 = valid                                                      */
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

/* Series-sense skin resistance (Ohm) from an offset-corrected node voltage. Pure arithmetic, no range policy:
   returns NAN unless 0 < v_node < v_ref and all inputs are finite (the result may be <= 0: short). */
static inline double eda_series_skin_ohm(double v_node, double v_ref, double r_sense_ohm, double r_exc_ohm) {
    if (!isfinite(v_node) || !isfinite(v_ref) || !isfinite(r_sense_ohm) || !isfinite(r_exc_ohm)) return NAN;
    if (!(v_node > 0.0) || !(v_node < v_ref)) return NAN;
    return r_sense_ohm * (v_ref - v_node) / v_node - r_exc_ohm;
}

/* Zero step acceptance for the series-sense topology: the open-electrode node voltage must be finite and small. */
static inline int eda_series_zero_acceptable(double v_open) {
    return isfinite(v_open) && fabs(v_open) <= (double)EDA_P1_ZERO_MAX_V;
}

static inline int eda_fe_config_valid(const eda_fe_config *c) {
    if (!(isfinite(c->r_series_ohm) && c->r_series_ohm > 0.0f)) return 0;
    if (!(isfinite(c->zero_us) && isfinite(c->node_offset_v))) return 0;
    if (c->topology == EDA_TOPOLOGY_FIXED_DIVIDER)
        return c->r_exc_ohm == 0.0f && c->node_offset_v == 0.0f;
    if (c->topology == EDA_TOPOLOGY_SERIES_SENSE)
        return isfinite(c->r_exc_ohm) && c->r_exc_ohm > 0.0f && c->zero_us == 0.0f &&
               eda_series_zero_acceptable((double)c->node_offset_v) &&
               isfinite(c->ref_min_v) && isfinite(c->ref_max_v) && c->ref_min_v > 0.0f && c->ref_max_v > c->ref_min_v;
    return 0;
}

static inline void eda__range_checks(eda_sample *s, double g, const eda_fe_config *c) {
    if (g < (double)c->contact_min_us) s->invalid |= EDA_INVALID_NO_CONTACT;
    if (g > (double)c->max_us) s->invalid |= EDA_INVALID_SHORTED;
}

static inline eda_sample eda_frame_finish(const eda_frame *f, const eda_fe_config *c) {
    eda_sample s; s.invalid = 0; s.raw_us = NAN; s.conductance_us = NAN; s.node_v = NAN; s.ref_v = NAN;
    if (!eda_fe_config_valid(c)) { s.invalid |= EDA_INVALID_CONFIG; return s; }
    if (!f->have_supply || f->supply_code <= 0) s.invalid |= EDA_INVALID_NO_SUPPLY;
    if (f->n_node < c->min_node_conversions || f->n_node <= 0) s.invalid |= EDA_INVALID_FEW_CONVERSIONS;
    if (f->rail) s.invalid |= EDA_INVALID_ADC_RAIL;
    if (f->n_node > 0) s.node_v = (float)((double)f->node_sum / (double)f->n_node) * AFE_ADS_LSB_V;
    if (f->have_supply) s.ref_v = (float)f->supply_code * AFE_ADS_LSB_V;
    if (!(f->have_supply && f->n_node > 0)) return s;

    if (c->topology == EDA_TOPOLOGY_FIXED_DIVIDER) {          /* unchanged DevKit arithmetic */
        float v0 = s.node_v, vs = s.ref_v;
        s.raw_us = afe_conductance_uS(v0, vs, c->r_series_ohm);
        if (isnan(s.raw_us)) s.invalid |= EDA_INVALID_OUT_OF_RANGE;
        else {
            float g = s.raw_us - c->zero_us;
            if ((double)g < (double)c->contact_min_us) s.invalid |= EDA_INVALID_NO_CONTACT;
            if ((double)g > (double)c->max_us) s.invalid |= EDA_INVALID_SHORTED;
            if (!s.invalid) s.conductance_us = g;
        }
        return s;
    }

    /* EDA_TOPOLOGY_SERIES_SENSE (P1) - computed in double from the integer frame sum */
    double vref = (double)f->supply_code * (double)AFE_ADS_LSB_V;
    double v = (double)f->node_sum / (double)f->n_node * (double)AFE_ADS_LSB_V - (double)c->node_offset_v;
    if (!(isfinite(vref) && vref >= (double)c->ref_min_v && vref <= (double)c->ref_max_v)) s.invalid |= EDA_INVALID_NO_SUPPLY;
    if (!isfinite(v) || !(vref > 0.0)) { s.invalid |= EDA_INVALID_OUT_OF_RANGE; return s; }
    if (v >= vref) { s.invalid |= EDA_INVALID_OUT_OF_RANGE; return s; }      /* impossible for this network */
    if (!(v > 0.0)) { s.invalid |= EDA_INVALID_NO_CONTACT; return s; }        /* open electrodes */
    double r_skin = eda_series_skin_ohm(v, vref, (double)c->r_series_ohm, (double)c->r_exc_ohm);
    if (isnan(r_skin)) { s.invalid |= EDA_INVALID_OUT_OF_RANGE; return s; }
    if (!(r_skin > 0.0)) { s.invalid |= EDA_INVALID_SHORTED; return s; }      /* short / beyond the short level */
    double g = 1.0e6 / r_skin;
    if (!isfinite(g)) { s.invalid |= EDA_INVALID_OUT_OF_RANGE; return s; }
    s.raw_us = (float)g;
    eda__range_checks(&s, g, c);
    if (!s.invalid) s.conductance_us = (float)g;
    return s;
}

#endif /* AURALIS_EDA_FRONTEND_H */
