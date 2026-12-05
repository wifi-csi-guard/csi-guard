"""Event-level fall detection: cut motion events, judge each one by how it ends. Owner: 김승제

Fixed 2 s windows could not tell a fall from walking (S108: 0 % fall recall), because a fall
is one short burst whose meaning is in its context: it rises fast, stops abruptly and is
followed by lying still (RT-Fall's sharp power decline, WiFall/DeFall's post-fall stillness).
So, like those works:

1. motion series per receiver: every 0.1 s, the spread over 0.5 s of the CSI shape (each
   packet divided by its own mean, as the ESP changes its gain per packet)
2. events: where any receiver rises above `ON_RATIO` x its quiet baseline; gaps shorter
   than `MERGE_S` are joined, so walking to the mat and the fall become one event
3. features of how each event ends, per receiver (falls end in a burst and an abrupt stop)
4. a logistic regression decides fall / not fall, `DECIDE_AFTER_S` after the event ends
   (enough to see the stillness that follows)

    python -m pi.models.feature.fall_event "G:/내 드라이브/csi-guard-data/sessions/S108"
"""
from __future__ import annotations

import argparse
import itertools
import pickle
import sys
import warnings
from collections import deque
from dataclasses import dataclass
from pathlib import Path

import numpy as np
from sklearn.linear_model import LogisticRegression
from sklearn.pipeline import make_pipeline
from sklearn.preprocessing import StandardScaler

STEP_S = 0.1  # motion series resolution
SPAN_S = 0.5  # spread of the CSI shape over this much time
ON_RATIO = 3.0  # event: motion above this many times the quiet baseline (empty room ~0.03 after the S107 fix)
MERGE_S = 1.0  # join events separated by less than this
MIN_EVENT_S = 0.4
END_S = 2.5  # "how it ends" looks at the last this-many seconds of an event
DECIDE_AFTER_S = 3.0  # decide this long after the event ends (post-fall stillness); 3 s alert goal (was 4, 12-05)
RECEIVERS = (1, 2, 3)
PER_RX = ["end_peak", "stop", "post", "drop"]  # duration and whole-event peak hurt: walking merges into the fall event
LOG_FEATURES = ("end_peak", "post")  # ratios to the quiet level: the model sees their log (5 GHz +2 falls, 12-05)
FEATURE_NAMES = [f"rx{r}_{n}" for r in RECEIVERS for n in PER_RX]
CACHE_TAG = [*FEATURE_NAMES, f"decide_after={DECIDE_AFTER_S}"]  # cached features are stale when either changes
IMPACT_HZ = 100.0  # `drop`: how fast the shape change settles after the peak, at 10 ms (0.1 s steps blur it)
DROP_TO = 0.3  # ... the seconds until it falls below this share of its peak. Falls ~1.5 s, lie-down / plop-sit ~3 s
#               (S304/S305 look-alike false alarms 17/19 -> 8/19 in LOSO; subjects were told to freeze after a fall)


def _shape(csi: np.ndarray) -> np.ndarray:
    """|CSI| of the strong subcarriers, each packet divided by its own mean (the ESP changes its gain per packet)."""
    a = np.abs(csi).astype(np.float32)
    a = a[:, np.isfinite(a).all(axis=0)]
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", RuntimeWarning)
        strong = a.mean(axis=0) > np.percentile(a.mean(axis=0), 30)  # weak subcarriers are mostly noise
        a = a[:, strong]
        return a / (a.mean(axis=1, keepdims=True) + 1e-9)


def impact_series(t: np.ndarray, csi: np.ndarray, t0: float, t1: float,
                  lo: float = -np.inf, hi: float = np.inf, shape: np.ndarray | None = None) -> tuple[np.ndarray, np.ndarray]:
    """Raw frames -> (grid, d) at IMPACT_HZ: mean change of the CSI shape between neighbouring 10 ms steps,
    NaN across packet gaps longer than 50 ms. lo/hi: compute only grid points in [lo, hi] (same grid and
    values as the full call, which costs 4x more on the live 20 s window). shape: `_shape(csi)` if already known."""
    a = _shape(csi) if shape is None else shape
    o = np.argsort(t)
    t, a = t[o], a[o]
    g = np.arange(max(t0, t[0]), min(t1, t[-1]), 1 / IMPACT_HZ)
    g = g[np.searchsorted(g, lo):np.searchsorted(g, hi, side="right")]
    if len(g) < 2:
        return g[1:], np.empty(0)
    x = np.stack([np.interp(g, t, a[:, k]) for k in range(a.shape[1])], axis=1)
    d = np.abs(np.diff(x, axis=0)).mean(axis=1)
    j = np.searchsorted(t, g[1:])
    d[(t[np.minimum(j, len(t) - 1)] - t[np.maximum(j - 1, 0)]) > 0.05] = np.nan
    return g[1:], d


def drop_time(g: np.ndarray, d: np.ndarray, end: float) -> float:
    """Seconds from the peak of the 0.1 s-smoothed d (within END_S before .. 0.5 s after the event end) until it
    falls below DROP_TO x that peak, searched up to DECIDE_AFTER_S after the end. NaN with too few packets."""
    w = (g >= end - END_S) & (g <= end + DECIDE_AFTER_S)
    gi, di = g[w], d[w]
    if np.isfinite(di).sum() < 3 * IMPACT_HZ:
        return np.nan
    s = np.convolve(np.nan_to_num(di), np.ones(10) / 10, "same")
    k = int(np.argmax(np.where(gi <= end + 0.5, s, -1)))
    below = np.flatnonzero(s[k:] < DROP_TO * s[k])
    return float((below[0] if len(below) else len(s) - k) / IMPACT_HZ)


def motion_series(t: np.ndarray, csi: np.ndarray, t0: float, t1: float,
                  shape: np.ndarray | None = None) -> tuple[np.ndarray, np.ndarray]:
    """Raw frames (time, complex CSI) -> (grid, motion) every STEP_S between t0 and t1.
    shape: `_shape(csi)` if already known."""
    a = (_shape(csi) if shape is None else shape).astype(np.float64)
    grid = np.arange(t0, t1, STEP_S)
    lo = np.searchsorted(t, grid - SPAN_S / 2)
    hi = np.searchsorted(t, grid + SPAN_S / 2)
    m = np.full(len(grid), np.nan)
    ok = hi - lo >= 10
    if ok.any():  # per-window mean / std from running sums instead of a loop over windows
        zero = np.zeros((1, a.shape[1]))
        s1 = np.concatenate([zero, np.cumsum(a, axis=0)])
        s2 = np.concatenate([zero, np.cumsum(a * a, axis=0)])
        i, j = lo[ok], hi[ok]
        n = (j - i)[:, None]
        mean = (s1[j] - s1[i]) / n
        std = np.sqrt(np.maximum((s2[j] - s2[i]) / n - mean * mean, 0.0))
        m[ok] = np.mean(std / (mean + 1e-9), axis=1)
    return grid, m


def baseline(m: np.ndarray) -> float:
    """Quiet level: a low percentile, so a room with someone moving most of the time still works."""
    v = m[np.isfinite(m)]
    return float(np.percentile(v, 10)) if len(v) else np.nan


def find_events(grid: np.ndarray, series: dict[int, np.ndarray], base: dict[int, float]) -> list[tuple[float, float]]:
    """[(start, end)] where any receiver is above ON_RATIO x its baseline."""
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", RuntimeWarning)  # grid edges without frames are NaN on every receiver
        ratio = np.nanmax(np.stack([series[r] / base[r] for r in series]), axis=0)
    on = np.nan_to_num(ratio) > ON_RATIO
    events: list[list[float]] = []
    for k in np.flatnonzero(on):
        t = grid[k]
        if events and t - events[-1][1] <= MERGE_S:
            events[-1][1] = t
        else:
            events.append([t, t])
    return [(a, b) for a, b in events if b - a >= MIN_EVENT_S]


def event_features(grid: np.ndarray, series: dict[int, np.ndarray], base: dict[int, float],
                   start: float, end: float, impact: dict[int, tuple[np.ndarray, np.ndarray]] | None = None) -> np.ndarray:
    """How the event ends, per receiver, relative to that receiver's baseline (NaN if missing).
    impact: rx -> impact_series(...), for `drop`."""
    out = []
    for r in RECEIVERS:
        if r not in series:
            out += [np.nan] * len(PER_RX)
            continue
        m, b = series[r] / base[r], base[r]
        tail = (grid >= max(start, end - END_S)) & (grid <= end)
        end_peak = np.nanmax(m[tail]) if tail.any() else np.nan
        just_after = np.nanmedian(m[(grid > end) & (grid <= end + 0.7)])
        post = np.nanmedian(m[(grid >= end + 1.0) & (grid <= end + DECIDE_AFTER_S)])
        drop = drop_time(*impact[r], end) if impact and r in impact else np.nan
        out += [end_peak, (end_peak - just_after) / end_peak, post, drop]
    return np.array(out, dtype=float)


@dataclass
class Event:
    start: float
    end: float
    x: np.ndarray
    label: str = ""  # session label at the end of the event (fall when a fall label overlaps its tail)
    rnd: str = ""


def session_events(path: str | Path) -> list[Event]:
    """Every motion event in a session, labeled from its label segments (host time)."""
    from pi.collect.session import load_session
    from pi.models.feature.svm import split_rounds

    s = load_session(path)
    t0 = max(rec.t[0] - s.offsets[rx] for rx, rec in s.recordings.items())
    t1 = min(rec.t[-1] - s.offsets[rx] for rx, rec in s.recordings.items())
    series, impact, grid = {}, {}, None
    for rx, rec in sorted(s.recordings.items()):
        grid, series[rx] = motion_series(rec.t - s.offsets[rx], rec.csi, t0, t1)
        impact[rx] = impact_series(rec.t - s.offsets[rx], rec.csi, t0, t1)
    base = {r: baseline(m) for r, m in series.items()}
    rounds = split_rounds(s.labels)
    round_start = [r[0][0] for r in rounds]
    sid = s.meta.get("session_id", Path(path).name)
    out = []
    for a, b in find_events(grid, series, base):
        if b + DECIDE_AFTER_S > grid[-1]:
            continue
        # the event ends with the fall: the person falls 1.5-3.5 s after the cue (reaction time), so the
        # event may end up to 2.5 s past the fall label; a twitch while lying afterwards is not the fall
        fall = any(l == "fall" and s0 <= b <= e + 2.5 and a < e for s0, e, l in s.labels)
        at_end = next((l for s0, e, l in s.labels if s0 <= b < e), "none")
        k = int(np.searchsorted(round_start, a, side="right"))
        out.append(Event(a, b, event_features(grid, series, base, a, b, impact), "fall" if fall else at_end, f"{sid}/r{k}"))
    return out


def augment(x: np.ndarray, y: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """Receivers are interchangeable and may drop out: every order of the 3 receivers, each also with one
    receiver missing (NaN). x: [n, len(FEATURE_NAMES)] grouped by receiver -> 24 x n rows."""
    n, k = len(x), len(PER_RX)
    z = np.concatenate([x.reshape(n, len(RECEIVERS), k)[:, list(o)].reshape(n, -1)
                        for o in itertools.permutations(range(len(RECEIVERS)))])
    out = [z]
    for r in range(len(RECEIVERS)):
        d = z.copy()
        d[:, r * k:(r + 1) * k] = np.nan
        out.append(d)
    return np.concatenate(out), np.tile(y, 6 * (len(RECEIVERS) + 1))


def make_model():
    return make_pipeline(StandardScaler(), LogisticRegression(C=1.0, class_weight="balanced", max_iter=1000))


class FallEventModel:
    def __init__(self, threshold: float = 0.5):
        self.threshold = threshold
        self.clf = make_model()

    def fit(self, x: np.ndarray, is_fall: np.ndarray) -> "FallEventModel":
        x, is_fall = augment(self._log(x), np.asarray(is_fall))
        self.fill = np.nanmedian(x, axis=0)
        self.clf.fit(self._fill(x), is_fall)
        return self

    @staticmethod
    def _log(x: np.ndarray) -> np.ndarray:
        x = np.array(x, dtype=float, ndmin=2)
        cols = [i for i, n in enumerate(FEATURE_NAMES) if n.split("_", 1)[1] in LOG_FEATURES]
        x[:, cols] = np.log(np.clip(x[:, cols], 1e-3, None))  # NaN (missing receiver) stays NaN
        return x

    def _fill(self, x: np.ndarray) -> np.ndarray:  # a receiver that dropped out: its typical value
        return np.where(np.isfinite(x), x, self.fill)

    def proba(self, x: np.ndarray) -> np.ndarray:
        return self.clf.predict_proba(self._fill(self._log(x)))[:, 1]


class LiveFallEvents:
    """The same detector on live data: called once per live decision with each receiver's recent frames.

    The quiet baseline comes from the last few minutes (one median per call), not from the 20 s
    window, so walking for 20 s doesn't raise it. Each event is judged once, DECIDE_AFTER_S after it ends.
    """
    HISTORY_S = 20.0
    WARMUP_CALLS = 30  # calibration: the first ~30 s only collect the quiet baseline (replay of S108: 4 false
    #                    alarms in the first 25 s without it)

    def __init__(self, model: FallEventModel, quiet_memory: int = 300):
        self.model = model
        self.done_until = -np.inf  # events ending at or before this were judged already
        self._quiet: dict[int, deque] = {}
        self._memory = quiet_memory
        self.judged = self.waiting = 0  # events judged / calls before the baseline was ready
        self.last_x: np.ndarray | None = None
        self.recent: deque = deque(maxlen=10)  # last judged events: probability and features

    def set_baseline(self, rx: int, level: float) -> None:
        """Empty-room calibration (dashboard device settings): the quiet memory starts from the measured
        level, so this receiver needs no warm-up and its baseline comes from an empty room."""
        q = self._quiet.setdefault(rx, deque(maxlen=self._memory))
        q.clear()
        q.extend([level] * self.WARMUP_CALLS)

    def check(self, frames: dict[int, tuple[np.ndarray, np.ndarray]], now: float) -> tuple[float, float, float] | None:
        """frames: rx -> (host times, complex CSI). Returns (start, end, fall probability) when a fall is
        decided now, else None."""
        series, shapes, grid = {}, {}, None
        for rx, (t, csi) in frames.items():
            if len(t) >= 50:
                shapes[rx] = _shape(csi)  # shared by the motion and 10 ms series: a third of the work
                grid, series[rx] = motion_series(t, csi, now - self.HISTORY_S, now, shapes[rx])
        if not series:
            return None
        base = {}
        for rx, m in series.items():
            recent = m[grid >= now - 1.0]
            q = self._quiet.setdefault(rx, deque(maxlen=self._memory))
            if np.isfinite(recent).any():
                q.append(float(np.nanmedian(recent)))
            base[rx] = float(np.percentile(q, 10)) if q else baseline(m)
        if min(len(q) for q in self._quiet.values()) < self.WARMUP_CALLS:
            self.waiting += 1
            return None
        found = None
        for a, b in find_events(grid, series, base):
            # an event cut by the moving 20 s window ends a little later each call: same event within MERGE_S
            if b <= self.done_until + MERGE_S or b + DECIDE_AFTER_S > now:
                continue
            # only when something is judged, and only the seconds `drop_time` looks at
            impact = {rx: impact_series(frames[rx][0], frames[rx][1], now - self.HISTORY_S, now,
                                        lo=b - END_S - 0.05, hi=b + DECIDE_AFTER_S + 0.05, shape=shapes[rx])
                      for rx in series}
            self.done_until = b
            self.judged += 1
            x = event_features(grid, series, base, a, b, impact)
            p = float(self.model.proba(x)[0])
            self.recent.append({"start": round(a, 1), "end": round(b, 1), "p": round(p, 3),  # why it was (not) a fall
                                **{n: None if not np.isfinite(v) else round(float(v), 2) for n, v in zip(FEATURE_NAMES, x)}})
            if p >= self.model.threshold:
                found = (a, b, p)
                self.last_x = x  # the alert's features: with the guardian's answer they become training data
        return found


def main() -> None:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser(description="Event-level fall detection, evaluated round by round")
    ap.add_argument("sessions", nargs="+")
    ap.add_argument("--threshold", type=float, default=0.5, help="fall probability needed for an alert")
    ap.add_argument("--save", default="data/models/fall_event.pkl")
    args = ap.parse_args()

    ev = [e for p in args.sessions for e in session_events(p)]
    x = np.stack([e.x for e in ev])
    y = np.array([e.label == "fall" for e in ev])
    rnd = np.array([e.rnd for e in ev])
    print(f"{len(ev)} events, {y.sum()} with a fall, rounds: {', '.join(sorted(set(rnd)))}")
    if len(set(rnd)) < 2 or y.sum() < 2:
        sys.exit("need at least 2 rounds with falls")

    p = np.zeros(len(ev))
    for r in sorted(set(rnd)):
        te = rnd == r
        p[te] = FallEventModel().fit(x[~te], y[~te]).proba(x[te])
    print("leave one round out (events found automatically, no plan times):")
    for thr in (0.3, 0.5, 0.7):
        hit = p >= thr
        fa = hit & ~y
        kinds = ", ".join(f"{e.label}@{e.end:.0f}s" for e, f in zip(ev, fa) if f)
        print(f"  threshold {thr:.1f}: falls {int((hit & y).sum())}/{int(y.sum())}, "
              f"false alarms {int(fa.sum())}/{int((~y).sum())}" + (f" ({kinds})" if kinds else ""))
    missed = [f"{e.rnd} {e.start:.0f}-{e.end:.0f}s p={q:.2f}" for e, q, f in zip(ev, p, y) if f and q < args.threshold]
    if missed:
        print("  missed at", args.threshold, ":", "; ".join(missed))

    if args.save:
        Path(args.save).parent.mkdir(parents=True, exist_ok=True)
        with open(args.save, "wb") as fh:
            # the package's class, not __main__'s: run with -m, pickle would record __main__.FallEventModel
            from pi.models.feature.fall_event import FallEventModel as Saved
            pickle.dump(Saved(args.threshold).fit(x, y), fh)
        print(f"saved model trained on all events -> {args.save}")


if __name__ == "__main__":
    main()
