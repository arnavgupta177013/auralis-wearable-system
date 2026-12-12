"""Identity of the frozen Model D deployment, as the device reports it.

The backend never evaluates Model D. These constants exist only so the gateway can confirm that a device runs the
frozen model and operating point before its outputs are contextualised. They are copied from the frozen model
(software/ml-models/wesad_edge_model/models/stress_lr_D_w30.json) and the firmware model digest; the tests
recompute every value from that file (tests/test_model_identity.py), so a change of the frozen model cannot go
unnoticed. Changing them requires the approval process for the frozen model.
"""

from __future__ import annotations

import struct
from typing import Final

MODEL_CONFIG: Final = "D"
FEATURE_SPEC_VERSION: Final = "stepc-1"
FEATURE_ORDER: Final = ("hr_mean", "eda_slope_rel", "scr_count_rel")
WINDOW_S: Final = 30
STEP_S: Final = 5
CALIBRATION_DURATION_S: Final = 300
#: FNV-1a digest of the frozen model constants and window contract (firmware_identity.h, auralis_model_d_digest).
MODEL_DIGEST: Final = "f52d357a"
#: Operating point OP1 on the logit scale, float64 as stored in the model JSON.
LOGIT_THRESHOLD_OP1: Final = 0.06438760147309143
#: Window decisions smoothed m-of-n (alert when >= m of the last n window decisions are positive).
SMOOTHING_M: Final = 4
SMOOTHING_N: Final = 5
SCORE_KIND: Final = "uncalibrated_logit"


def f32(x: float) -> float:
    """The float32 value nearest to ``x`` (what the device holds and sends)."""
    return float(struct.unpack("<f", struct.pack("<f", x))[0])


#: The threshold as the device sends it in every INFERENCE record.
LOGIT_THRESHOLD_OP1_F32: Final = f32(LOGIT_THRESHOLD_OP1)
