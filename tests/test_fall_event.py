"""Event-level fall detector on synthetic receivers: one fall, judged once, after the stillness."""
import numpy as np

from pi.models.feature import fall_event as fe

RATE, N_SUB = 100, 40


def level(t):
    """CSI shape spread over time: quiet, walk, fall (short big burst, abrupt stop), quiet, slow lie-down."""
    if 20 <= t < 28:
        return 0.10
    if 28 <= t < 29:
        return 0.35
    if 45 <= t < 49:
        return 0.08
    return 0.02


def frames(rng, until):
    t = np.arange(0, until, 1 / RATE)
    base = 30 + 10 * np.sin(np.arange(N_SUB) * 0.3)
    amp = base * (1 + np.array([level(x) for x in t])[:, None] * rng.normal(0, 1, (len(t), N_SUB)))
    return t, (amp * np.exp(1j * rng.uniform(0, 2 * np.pi, (len(t), 1)))).astype(np.complex64)


class Stub:
    """Fall when receiver 1's end peak is well above its quiet level (the real model is a logistic regression)."""
    threshold = 0.5

    def proba(self, x):
        return np.array([1.0 if x[fe.FEATURE_NAMES.index("rx1_end_peak")] > 8 else 0.0])


def test_live_events_report_the_fall_once_after_the_stillness():
    rng = np.random.default_rng(0)
    t, csi = frames(rng, 60)
    warm = fe.LiveFallEvents(Stub())  # default: the first 30 calls only calibrate the quiet baseline
    assert all(warm.check({r: (t[t <= n], csi[t <= n]) for r in (1, 2, 3)}, n) is None for n in np.arange(10, 39, 1.0))
    live = fe.LiveFallEvents(Stub())
    live.WARMUP_CALLS = 0
    found = []
    for now in np.arange(10, 60, 1.0):
        m = t <= now
        ev = live.check({r: (t[m], csi[m]) for r in (1, 2, 3)}, now)
        if ev:
            found.append((now, ev))
    assert len(found) == 1  # the walk-and-fall event once; the slow lie-down (45-49 s) is not a fall
    now, (start, end, p) = found[0]
    assert 19 <= start <= 21 and 28.5 <= end <= 29.6  # walking and the fall are one event, ending with the fall
    assert end + fe.DECIDE_AFTER_S <= now <= end + fe.DECIDE_AFTER_S + 1.0
    assert p == 1.0
