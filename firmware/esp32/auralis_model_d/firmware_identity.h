/*
 * firmware_identity.h - firmware version and build identity, reported at boot by both builds.
 *
 * AURALIS_SOURCE_DIGEST is the first 32 bits of the SHA-256 over the sketch's source files (LF line endings), passed
 * by firmware/esp32/tools/firmware_build.py as a compiler define and recorded in its build manifest. A build made any
 * other way (e.g. the Arduino IDE) reports 0 = "identity unknown": its evidence cannot be tied to a manifest.
 * AURALIS_DIAGNOSTIC_BUILD selects the diagnostic / benchmark firmware (alert actuator held off); default 0 = normal.
 */
#ifndef AURALIS_FIRMWARE_IDENTITY_H
#define AURALIS_FIRMWARE_IDENTITY_H

#define AURALIS_FIRMWARE_NAME    "auralis_model_d"
#define AURALIS_FIRMWARE_VERSION "0.5.0"

#ifndef AURALIS_SOURCE_DIGEST
#define AURALIS_SOURCE_DIGEST 0x00000000u
#endif

#ifndef AURALIS_DIAGNOSTIC_BUILD
#define AURALIS_DIAGNOSTIC_BUILD 0
#endif

#include <stdint.h>
#include <string.h>
#include "stress_lr_D_w30.h"

/* FNV-1a (32-bit) over the frozen model constants as float32 bits (little-endian byte order, explicitly), the window
   contract and the feature order. firmware/esp32/tools/device_evidence.py recomputes it from
   models/stress_lr_D_w30.json: a device reporting another value runs another model. */
static inline uint32_t auralis_fnv_byte(uint32_t h, uint8_t b) { return (h ^ b) * 16777619u; }
static inline uint32_t auralis_fnv_u32(uint32_t h, uint32_t v) {
    for (int i = 0; i < 4; i++) h = auralis_fnv_byte(h, (uint8_t)(v >> (8 * i)));
    return h;
}
static inline uint32_t auralis_f32_bits(float f) { uint32_t u; memcpy(&u, &f, 4); return u; }
static inline uint32_t auralis_model_digest(void) {
    uint32_t h = 2166136261u;
    for (int i = 0; i < AURALIS_N_FEATURES; i++) h = auralis_fnv_u32(h, auralis_f32_bits((float)AURALIS_WEIGHTS[i]));
    h = auralis_fnv_u32(h, auralis_f32_bits((float)AURALIS_BIAS));
    for (int i = 0; i < AURALIS_N_FEATURES; i++) h = auralis_fnv_u32(h, auralis_f32_bits((float)AURALIS_IMPUTER_MEDIANS[i]));
    h = auralis_fnv_u32(h, auralis_f32_bits((float)AURALIS_LOGIT_THRESHOLD_OP1));
    const uint32_t ints[8] = { AURALIS_N_FEATURES, AURALIS_WINDOW_S, AURALIS_STEP_S, AURALIS_FS_BVP_HZ, AURALIS_FS_EDA_HZ,
                               AURALIS_SMOOTH_M, AURALIS_SMOOTH_N, AURALIS_CAL_DURATION_S };
    for (int i = 0; i < 8; i++) h = auralis_fnv_u32(h, ints[i]);
    for (const char *p = AURALIS_FEATURE_ORDER; *p; p++) h = auralis_fnv_byte(h, (uint8_t)*p);
    return h;
}

#endif /* AURALIS_FIRMWARE_IDENTITY_H */
