"""Feature-based classifier: amplitude features per window + RBF SVM. Owner: 김승제

Plugs into pi.eval.evaluate.cross_validate (fit / predict), like the CNN, so
both are judged on the same windows, splits and metrics.

One "all-in-one" session (dashboard plan 종합) repeats the same rounds of
빈 방 · 움직임 · 정지 · 낙상. With a single person there is nothing to split by
person, so it is evaluated round by round: train on the other rounds, test on
the held-out one (no window of the test round is ever seen in training).

Borrowed from the Valeo in-cabin radar SVM (LPD): standardized window features
including linear-regression slopes over the window, a tuned score threshold for
the alarm class instead of plain argmax (here: fall probability >= threshold),
and a final 2-of-3 vote over recent windows (pi.detector.live StateConfirmer).

    python -m pi.models.feature.svm "G:/내 드라이브/csi-guard-data/sessions/S101"
"""
from __future__ import annotations

import argparse
import pickle
import sys
import warnings
from pathlib import Path

import numpy as np
from sklearn.calibration import CalibratedClassifierCV
from sklearn.pipeline import make_pipeline
from sklearn.preprocessing import StandardScaler
from sklearn.svm import SVC

from pi.config import DEFAULT_RESAMPLE
from pi.eval.dataset import WindowSet, build
from pi.config import LABELS
from pi.eval.metrics import format_report, report
from pi.eval.split import assert_no_leak, leave_one_group_out

SMOOTH_S = 0.1  # moving average before anything else: raw ESP amplitude is noisy sample to sample
BURST_S = 0.25  # short sub-windows for "sudden" motion (a fall is a burst, walking is steady)
BANDS_HZ = ((0.3, 1), (1, 2), (2, 4), (4, 8), (8, 20))
PROFILE_GROUPS = 8

FEATURE_NAMES = (
    ["motion_mean", "motion_median", "motion_p90", "motion_max", "speed",
     "band_std", "band_range", "burst_max", "burst_ratio", "pc1_share", "band_slope", "burst_slope"]
    + [f"pc1_{a:g}_{b:g}hz" for a, b in BANDS_HZ]
    + [f"profile_{k}" for k in range(PROFILE_GROUPS)]
)


def _moving_avg(x: np.ndarray, k: int) -> np.ndarray:
    c = np.cumsum(np.vstack([np.zeros((1, x.shape[1])), x]), axis=0)
    return (c[k:] - c[:-k]) / k


def _slope(y: np.ndarray, dt: float) -> float:
    """Least-squares slope per second (Valeo features 19-20: trend over the window)."""
    t = np.arange(len(y)) * dt
    t -= t.mean()
    return float((t * (y - y.mean())).sum() / ((t * t).sum() + 1e-12))


def window_features(a: np.ndarray, rate_hz: float) -> np.ndarray:
    """One window of amplitude (n_samples, n_sub) -> feature vector (len(FEATURE_NAMES),)."""
    a = a[:, np.isfinite(a).any(axis=0)]  # drop dead subcarriers (DC, invalid first word)
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", RuntimeWarning)
        col = np.nanmean(a, axis=0)
        a = np.where(np.isfinite(a), a, col)  # short resampling gaps -> column mean
        # ESP changes its receive gain (AGC) packet by packet: on real sessions the whole-band level of an
        # empty room jumps by ~20-35 % within 2 s. Dividing each packet by its own mean keeps only the shape
        # across subcarriers, which is what a person changes; the level itself is kept as the band features.
        level = a.mean(axis=1, keepdims=True)
        rel = a / (level + 1e-9)
    k_s = max(1, int(round(SMOOTH_S * rate_hz)))
    s = _moving_avg(rel, k_s)

    motion = s.std(axis=0)  # per subcarrier: how much the shape changes in this window
    band = _moving_avg(level / (level.mean() + 1e-9), k_s)[:, 0]  # whole-band level over time (gain + body)
    k = max(2, int(round(BURST_S * rate_hz)))
    n_sub_win = len(s) // k
    burst = s[: n_sub_win * k].reshape(n_sub_win, k, -1).std(axis=1).mean(axis=1)

    centered = s - s.mean(axis=0)
    u, sv, _ = np.linalg.svd(centered, full_matrices=False)
    pc1 = u[:, 0] * sv[0]  # dominant common change across subcarriers
    pc1_share = sv[0] ** 2 / (np.sum(sv ** 2) + 1e-12)
    power = np.abs(np.fft.rfft(pc1)) ** 2
    freqs = np.fft.rfftfreq(len(pc1), 1.0 / rate_hz)
    total = power[freqs >= BANDS_HZ[0][0]].sum() + 1e-12
    bands = [power[(freqs >= lo) & (freqs < hi)].sum() / total for lo, hi in BANDS_HZ]

    # ponytail: the static profile tells empty from still in THIS layout only; drop it to test another layout
    prof = np.array([g.mean() for g in np.array_split(rel.mean(axis=0), PROFILE_GROUPS)])

    return np.concatenate([
        [motion.mean(), np.median(motion), np.percentile(motion, 90), motion.max(),
         np.abs(np.diff(s, axis=0)).mean(), band.std(), np.ptp(band),
         burst.max(), burst.max() / (np.median(burst) + 1e-9), pc1_share,
         _slope(band, 1.0 / rate_hz), _slope(burst, k / rate_hz)],
        bands, prof,
    ])


def features(x: np.ndarray, rate_hz: float = DEFAULT_RESAMPLE.rate_hz) -> np.ndarray:
    """Windows (n, n_samples, n_sub) -> (n, len(FEATURE_NAMES)) float."""
    amp = np.abs(x).astype(np.float32)
    return np.nan_to_num(np.stack([window_features(w, rate_hz) for w in amp])) if len(amp) else \
        np.empty((0, len(FEATURE_NAMES)))


class SvmModel:
    def __init__(self, c: float = 10.0, rate_hz: float = DEFAULT_RESAMPLE.rate_hz, fall_threshold: float = 0.5):
        self.rate_hz = rate_hz
        # fall when its probability reaches this, else the most likely other state; lower = fewer missed
        # falls, more false alarms (tuned like the Valeo SVM threshold, see the sweep printed by main)
        self.fall_threshold = fall_threshold
        # balanced: falls are a small share of the windows but count as much as the rest;
        # probability: the live detector averages class probabilities over the receivers
        svc = SVC(C=c, gamma="scale", class_weight="balanced")
        self.clf = make_pipeline(StandardScaler(), CalibratedClassifierCV(svc, cv=3, ensemble=False))

    def fit(self, x: np.ndarray, y: np.ndarray) -> "SvmModel":
        self.clf.fit(features(x, self.rate_hz), y)
        return self

    def predict(self, x: np.ndarray) -> np.ndarray:
        return self.labels_from_proba(self.predict_proba(x))

    def labels_from_proba(self, p: np.ndarray) -> np.ndarray:
        """Rows of class probabilities -> labels, with the fall threshold (also used live on averaged rows)."""
        return pick_labels(self.classes, p, self.fall_threshold)

    # what pi.detector.live needs (same as the CNN)
    @property
    def classes(self) -> np.ndarray:
        return self.clf.classes_

    def predict_proba(self, x: np.ndarray) -> np.ndarray:
        return self.clf.predict_proba(features(x, self.rate_hz))


def pick_labels(classes: np.ndarray, p: np.ndarray, fall_threshold: float) -> np.ndarray:
    classes = np.asarray(classes)
    if "fall" not in classes:
        return classes[p.argmax(axis=1)]
    f = int(np.flatnonzero(classes == "fall")[0])
    others = p.copy()
    others[:, f] = -1
    return np.where(p[:, f] >= fall_threshold, "fall", classes[others.argmax(axis=1)])


def split_rounds(segments: list[tuple[float, float, str]]) -> list[list[tuple[float, float, str]]]:
    """A new round starts at every 빈 방 (empty) segment; segments before the first one join round 1."""
    rounds: list[list] = [[]]
    for seg in sorted(segments):
        if seg[2] == "empty" and any(s[2] != "empty" for s in rounds[-1]):
            rounds.append([])
        rounds[-1].append(seg)
    return [r for r in rounds if r]


def session_rounds(paths: list[str | Path]) -> WindowSet:
    """Windows of every receiver, one clip per (session, receiver, round); the group is (session, round)."""
    from pi.collect.session import load_session

    def items():
        for p in paths:
            s = load_session(p)
            sid = s.meta.get("session_id", Path(p).name)
            for rx_id, rec in sorted(s.recordings.items()):
                for k, segs in enumerate(split_rounds(s.labels_for(rx_id)), 1):
                    yield rec, segs, s.person, f"{sid}/r{k}/rx{rx_id}"

    return build(items())


def round_groups(ws: WindowSet) -> np.ndarray:
    """'S101/r2' for every window (session and round, without the receiver)."""
    return np.array([ws.sources[c].rsplit("/", 1)[0] for c in ws.clip])


def main() -> None:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser(description="SVM on collected sessions, evaluated round by round")
    ap.add_argument("sessions", nargs="+", help="session folders")
    ap.add_argument("--c", type=float, default=10.0, help="SVM C")
    ap.add_argument("--fall-threshold", type=float, default=0.5, help="fall probability needed to call a fall")
    ap.add_argument("--save", default="data/models/svm.pkl", help="model trained on everything ('' = don't save)")
    args = ap.parse_args()

    ws = session_rounds(args.sessions)
    groups = round_groups(ws)
    names = sorted(set(groups))
    print(f"{len(ws)} windows ({', '.join(f'{k} {v}' for k, v in sorted(zip(*np.unique(ws.y, return_counts=True))))})"
          f" from {len(ws.sources)} clips, {len(names)} rounds: {', '.join(names)}", flush=True)
    if len(names) < 2:
        sys.exit("need at least 2 rounds (each starts with 빈 방) to hold one out; use the dashboard plan 종합")

    probs, truth = [], []
    model = None
    for name, train, test in leave_one_group_out(groups):
        assert_no_leak(groups, train, test)
        model = SvmModel(args.c, ws.rate_hz).fit(ws.x[train], ws.y[train])
        p = model.predict_proba(ws.x[test])
        r = report(ws.y[test], pick_labels(model.classes, p, args.fall_threshold), LABELS)
        print(f"  test {name}: {r.n} windows, accuracy {r.accuracy:.0%}, fall recall {r.fall_recall:.0%}, "
              f"false alarm {r.false_alarm_rate:.0%}")
        probs.append(p)
        truth.append(ws.y[test])
    p, y = np.concatenate(probs), np.concatenate(truth)
    print(format_report(report(y, pick_labels(model.classes, p, args.fall_threshold), LABELS),
                        title=f"SVM, leave one round out, fall threshold {args.fall_threshold:g}"))
    print("\nfall threshold sweep (same held-out windows; pick with --fall-threshold):")
    print("  threshold  fall recall  false alarm  accuracy")
    for thr in (0.2, 0.3, 0.4, 0.5, 0.6, 0.7, 0.8):
        r = report(y, pick_labels(model.classes, p, thr), LABELS)
        print(f"  {thr:9.1f}  {r.fall_recall:11.0%}  {r.false_alarm_rate:11.0%}  {r.accuracy:8.0%}")

    if args.save:
        Path(args.save).parent.mkdir(parents=True, exist_ok=True)
        with open(args.save, "wb") as fh:
            from pi.models.feature.svm import SvmModel as Saved  # not __main__.SvmModel when run with -m
            pickle.dump(Saved(args.c, ws.rate_hz, args.fall_threshold).fit(ws.x, ws.y), fh)
        print(f"saved model trained on all rounds -> {args.save}")


if __name__ == "__main__":
    main()
