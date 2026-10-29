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


@dataclass(frozen=True)
class IngestConfig:
    port: int = 5005  # UDP port, see protocol/SPEC.md
    disconnect_timeout_s: float = 10.0  # no message for this long -> receiver marked disconnected
    buffer_s: float = 30.0  # how much recent data to keep per receiver


DEFAULT_INGEST = IngestConfig()
