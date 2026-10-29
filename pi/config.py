"""Tunable numbers for the Pi pipeline.

Keep values that depend on the hardware or the dataset here, not in code,
so switching from WiFall to ESP32-C5 data only needs a config change.
"""
from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class ResampleConfig:
    rate_hz: float = 100.0  # output rate after resampling
    max_gap_s: float = 0.2  # gaps longer than this become NaN instead of being interpolated


DEFAULT_RESAMPLE = ResampleConfig()
