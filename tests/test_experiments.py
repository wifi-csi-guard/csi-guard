import numpy as np

from pi.experiments import score
from pi.experiments.camera_baseline import detect_falls
from pi.experiments.fresnel_sim import body_points, motion_index


def test_score_counts_falls_and_false_alarms():
    falls = [(10.0, 13.0), (30.0, 33.0)]
    assert score([12.0, 35.5, 50.0], falls) == (2, 1)  # 35.5 is within 3.5 s after the second fall


def test_camera_rule_needs_a_fast_drop_then_lying():
    t = np.arange(0, 10, 1 / 15)
    cy = np.where(t < 4, 0.45, np.where(t < 4.6, 0.45 + (t - 4) * 0.5, 0.75))  # torso drops 0.3 in 0.6 s
    ang = np.where(t < 4.6, 10.0, 80.0)  # then horizontal
    assert len(detect_falls(t, cy, ang)) == 1
    assert detect_falls(t, cy, np.full_like(t, 10.0)) == []  # sat down: dropped but stays upright
    assert detect_falls(t, np.full_like(t, np.nan), ang) == []  # dark: no person found, nothing detected


def test_fresnel_model_is_zero_when_still_and_positive_when_moving():
    tx, rx = [0.0, 2.0, 0.8], [4.0, 2.0, 0.8]
    still = [body_points((2.0, 2.5), 1.0)] * 20
    sway = [body_points((2.0, 2.5 + 0.05 * np.sin(2 * np.pi * s)), 1.0) for s in np.linspace(0, 1, 20)]
    assert motion_index(tx, rx, still) < 1e-9 < 1e-3 < motion_index(tx, rx, sway)
