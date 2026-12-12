"""AURALIS backend gateway: BLE session compatibility, canonical data contracts and the application API foundation.

The backend consumes and contextualises the outputs of the frozen embedded Model D pipeline. It never re-scores,
re-thresholds or re-classifies physiological stress. Stress detection here means the WESAD laboratory stressor
(TSST); it is not panic or anxiety detection and AURALIS is not a medical device.
"""

__version__ = "0.1.0"
