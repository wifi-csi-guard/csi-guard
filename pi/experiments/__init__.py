"""Experiments for the final report: camera baseline, Fresnel simulation, replay check, result tables.

Shared scoring: a detection at time t (session seconds) counts for a fall label (start, end) when
start - 0.5 <= t <= end + 3.5 (the person falls 1.5-3.5 s after the cue); any other detection is
a false alarm. Wi-Fi and camera are scored the same way.
"""
from __future__ import annotations

FALL_BEFORE_S = 0.5
FALL_AFTER_S = 3.5


def score(times: list[float], falls: list[tuple[float, float]]) -> tuple[int, int]:
    """(falls detected, false alarms) for detection times against fall label segments."""
    hit = sum(any(a - FALL_BEFORE_S <= t <= b + FALL_AFTER_S for t in times) for a, b in falls)
    fa = sum(not any(a - FALL_BEFORE_S <= t <= b + FALL_AFTER_S for a, b in falls) for t in times)
    return hit, fa
