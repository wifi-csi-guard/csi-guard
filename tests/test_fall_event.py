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


def test_drop_time_is_short_for_an_abrupt_stop_and_long_for_a_slow_settle():
    t = np.arange(0, 12, 0.01)
    rng = np.random.default_rng(1)
    base = 30 + 10 * np.sin(np.arange(N_SUB) * 0.3)

    def csi(envelope):
        amp = base * (1 + envelope[:, None] * rng.normal(0, 1, (len(t), N_SUB)))
        return amp.astype(np.complex64)

    abrupt = np.where((t >= 4) & (t < 5), 0.3, 0.01)  # burst, then still at once
    slow = np.where((t >= 4) & (t < 5), 0.3, 0.01) + np.where(t >= 5, 0.3 * np.exp(-(t - 5) / 1.5), 0)
    fast = fe.drop_time(*fe.impact_series(t, csi(abrupt), 0, 12), end=5.0)
    settle = fe.drop_time(*fe.impact_series(t, csi(slow), 0, 12), end=5.0)
    assert fast < 0.5 < 1.5 < settle


def test_augment_permutes_receivers_and_drops_one():
    k = len(fe.PER_RX)
    x = np.concatenate([np.full(k, 1.0), np.full(k, 2.0), np.full(k, 3.0)])[None]
    xa, ya = fe.augment(x, np.array([True]))
    assert xa.shape == (24, 3 * k) and ya.all()
    assert {tuple(r[::k]) for r in xa[:6]} == {(1, 2, 3), (1, 3, 2), (2, 1, 3), (2, 3, 1), (3, 1, 2), (3, 2, 1)}
    assert np.isnan(xa[6:]).any(axis=1).all()


def test_fast_paths_match_the_plain_computation():
    """motion_series (running sums) = per-window loop; impact_series on [lo, hi] = that slice of the full call."""
    t, csi = frames(np.random.default_rng(1), 40)
    a = fe._shape(csi)
    grid, m = fe.motion_series(t, csi, 5, 35)
    for k in range(0, len(grid), 7):
        i, j = np.searchsorted(t, grid[k] - fe.SPAN_S / 2), np.searchsorted(t, grid[k] + fe.SPAN_S / 2)
        x = a[i:j]
        assert np.isclose(m[k], np.mean(x.std(axis=0) / (x.mean(axis=0) + 1e-9)), rtol=1e-4)
    g, d = fe.impact_series(t, csi, 0, 40)
    gw, dw = fe.impact_series(t, csi, 0, 40, lo=25.0, hi=31.0, shape=a)
    k = np.searchsorted(g, gw[0])
    assert np.array_equal(g[k:k + len(gw)], gw) and np.allclose(d[k:k + len(dw)], dw, equal_nan=True)
    assert gw[0] >= 25.0 and gw[-1] <= 31.0
