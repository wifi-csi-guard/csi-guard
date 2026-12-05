"""Learning loop: the fall model gets more accurate as data comes in.

Training data, all labeled:
1. every recorded session under the sessions root (dashboard collection): motion events cut and
   labeled as in `fall_event.session_events`, cached per session (a saved session doesn't change)
2. guardian feedback (data/processed/detections.jsonl): the features of each alert with the
   guardian's answer, "confirmed" = fall, "false_alarm" = not a fall. These are exactly the
   mistakes the deployed model makes in this home, so each one teaches the next version.

Every run:
- cross-validates by session (by round while fewer than 3 sessions have falls): fall recall and
  false-alarm rate of a model that never saw the tested data
- learning curve: the same test with 1, 2, ... training sessions, to show accuracy vs. data
- trains on everything and deploys it only if the cross-validation meets the targets
  (pi.config EvalTargets: recall >= 80 %, false alarms <= 20 %); every version is kept in
  data/models/history with its numbers, so a bad run never replaces a good model.

The dashboard runs this after each saved session and each guardian answer (`Learner`), and
hot-swaps the live model.

    python -m pi.models.feature.learn                 # sessions root: the Drive team folder
    python -m pi.models.feature.learn data/raw/sessions --no-deploy
"""
from __future__ import annotations

import argparse
import json
import os
import pickle
import sys
import threading
import time
import traceback
from pathlib import Path
from typing import Callable

import numpy as np

from pi.config import DEFAULT_TARGETS
from pi.models.feature import fall_event as fe

MODEL = Path("data/models/fall_event.pkl")
HISTORY = Path("data/models/history")
CACHE = Path("data/processed/event_cache")
FEEDBACK = Path("data/processed/detections.jsonl")
THRESHOLD = 0.7  # alert threshold when no model is deployed yet (the deployed one keeps its own)
# 2.4 GHz sessions S201-S206: the motion index follows level steps, not movement (empty room 2-4x the quiet
# level, label-vs-signal correlation 0.09-0.44 vs 0.64-0.83 at 5 GHz); training without them costs nothing
# at 5 GHz (12-05). The data stays on the Drive; see data/PROTOCOL.md.
EXCLUDED_BANDS = {"2.4g"}


def session_dirs(root: str | Path) -> list[Path]:
    root = Path(root)
    return sorted(p for p in root.iterdir() if (p / "meta.json").exists()) if root.is_dir() else []


def cached_events(path: Path, cache: Path = CACHE) -> list[fe.Event]:
    """Events of one session, from the cache while the session's files are unchanged."""
    stamp = [(f.name, f.stat().st_size, int(f.stat().st_mtime)) for f in sorted(path.iterdir())
             if f.is_file() and f.suffix in (".bin", ".csv", ".json")]
    c = cache / f"{path.name}.pkl"
    if c.exists():
        with open(c, "rb") as fh:
            saved = pickle.load(fh)  # ponytail: our own cache files only
        if saved.get("stamp") == stamp and saved.get("features") == fe.FEATURE_NAMES:
            return saved["events"]
    ev = fe.session_events(path)
    cache.mkdir(parents=True, exist_ok=True)
    with open(c, "wb") as fh:
        pickle.dump({"stamp": stamp, "features": fe.FEATURE_NAMES, "events": ev}, fh)
    return ev


def feedback_events(path: Path = FEEDBACK) -> list[fe.Event]:
    """Guardian answers with the alert's features; the last answer per alert wins (it can be corrected)."""
    last = {}
    if path.exists():
        for line in path.read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            r = json.loads(line)
            key = (r.get("wall"), r.get("id"))  # ids restart with every dashboard run
            if r.get("action") in ("confirmed", "false_alarm") and r.get("x") and len(r["x"]) == len(fe.FEATURE_NAMES):
                last[key] = r
            else:
                last.pop(key, None)  # set back to "not handled"
    return [fe.Event(0.0, 0.0, np.array(r["x"], dtype=float), "fall" if r["action"] == "confirmed" else "false_alarm",
                     f"feedback/{r.get('wall')}") for r in last.values()]


def _fit_predict(x, y, train, test, thr):
    if y[train].sum() < 2 or (~y[train]).sum() < 2:
        return None
    return fe.FallEventModel(thr).fit(x[train], y[train]).proba(x[test])


def _scores(p, y, thr) -> dict:
    ok = np.isfinite(p)
    hit = ok & (p >= thr)
    falls, others = int((ok & y).sum()), int((ok & ~y).sum())
    return {"recall": float((hit & y).sum() / falls) if falls else None,
            "false_alarm": float((hit & ~y).sum() / others) if others else None,
            "falls": falls, "others": others}


def cross_validate(x, y, groups, thr) -> dict:
    p = np.full(len(y), np.nan)
    for g in np.unique(groups):
        te = groups == g
        q = _fit_predict(x, y, ~te, te, thr)
        if q is not None:
            p[te] = q
    return _scores(p, y, thr)


def learning_curve(x, y, groups, thr) -> list[dict]:
    """Recall / false alarms on each held-out unit when training on the first k other units (in time order)."""
    units = sorted(set(groups) - {g for g in groups if str(g).startswith("feedback")})
    out = []
    for k in range(1, len(units)):
        p = np.full(len(y), np.nan)
        for g in units:
            train_units = [u for u in units if u != g][:k]
            q = _fit_predict(x, y, np.isin(groups, train_units), groups == g, thr)
            if q is not None:
                p[groups == g] = q
        s = _scores(p, y, thr)
        if s["falls"]:
            out.append({"train_units": k, **s})
    return out


def learn(root: str | Path, feedback: Path = FEEDBACK, model_path: Path = MODEL, history: Path = HISTORY,
          cache: Path = CACHE, deploy: bool = True, log: Callable[[str], None] = print) -> tuple[dict, object]:
    t0 = time.time()
    events, used, skipped = [], [], []
    for p in session_dirs(root):
        band = json.loads((p / "meta.json").read_text(encoding="utf-8")).get("band")
        if band in EXCLUDED_BANDS:
            skipped.append(f"{p.name}: {band} 제외")
            continue
        try:
            ev = cached_events(p, cache)
        except Exception as e:  # unreadable or label-less session: report, don't stop learning
            skipped.append(f"{p.name}: {type(e).__name__}")
            continue
        if ev:
            events += ev
            used.append(p.name)
    fb = feedback_events(feedback)
    events += fb
    if not events:
        raise RuntimeError("학습할 데이터가 없습니다")
    x = np.stack([e.x for e in events])
    y = np.array([e.label == "fall" for e in events])
    sess = np.array([e.rnd.split("/")[0] for e in events])
    by_session = len({s for s, f in zip(sess, y) if f and s != "feedback"}) >= 3
    groups = sess if by_session else np.array([e.rnd for e in events])
    thr = THRESHOLD
    if model_path.exists():
        with open(model_path, "rb") as fh:
            thr = pickle.load(fh).threshold
    cv = cross_validate(x, y, groups, thr)
    curve = learning_curve(x, y, groups, thr)
    t = DEFAULT_TARGETS
    passed = cv["recall"] is not None and cv["recall"] >= t.fall_recall and \
        cv["false_alarm"] is not None and cv["false_alarm"] <= t.false_alarm_rate
    model = fe.FallEventModel(thr).fit(x, y)
    version = time.strftime("%Y%m%d-%H%M%S")
    history.mkdir(parents=True, exist_ok=True)
    with open(history / f"fall_event-{version}.pkl", "wb") as fh:
        pickle.dump(model, fh)
    deployed = deploy and passed
    if deployed:  # atomic: the dashboard may be loading it
        model_path.parent.mkdir(parents=True, exist_ok=True)
        tmp = model_path.with_suffix(".tmp")
        with open(tmp, "wb") as fh:
            pickle.dump(model, fh)
        os.replace(tmp, model_path)
    rec = {"version": version, "at": time.strftime("%Y-%m-%d %H:%M:%S"), "sessions": used, "skipped": skipped,
           "events": len(events), "falls": int(y.sum()), "feedback": len(fb), "unit": "session" if by_session else "round",
           "threshold": thr, "cv": cv, "curve": curve, "passed": bool(passed), "deployed": bool(deployed),
           "targets": {"recall": t.fall_recall, "false_alarm": t.false_alarm_rate}, "seconds": round(time.time() - t0, 1)}
    with open(history / "log.jsonl", "a", encoding="utf-8") as fh:
        fh.write(json.dumps(rec, ensure_ascii=False) + "\n")
    log(f"학습 {version}: 세션 {len(used)}개 · 사건 {len(events)} (낙상 {int(y.sum())}, 피드백 {len(fb)}) · "
        f"탐지 {_pct(cv['recall'])} · 오탐 {_pct(cv['false_alarm'])} · " + ("배포" if deployed else "기존 모델 유지"))
    return rec, model


def read_history(history: Path = HISTORY, last: int = 30) -> list[dict]:
    p = history / "log.jsonl"
    if not p.exists():
        return []
    return [json.loads(x) for x in p.read_text(encoding="utf-8").splitlines() if x.strip()][-last:]


def _pct(v) -> str:
    return "-" if v is None else f"{v:.0%}"


class Learner:
    """Runs `learn` in the background for the dashboard; triggers that arrive while it runs are merged."""

    def __init__(self, root: str | Path, on_model: Callable[[object], None] | None = None,
                 on_event: Callable[[str], None] | None = None, auto: bool = True, **paths):
        self.root, self.on_model, self.on_event, self.auto, self.paths = root, on_model, on_event, auto, paths
        self.running = False
        self.reason: str | None = None
        self.error: str | None = None
        self._pending: str | None = None
        self._lock = threading.Lock()

    def trigger(self, reason: str, manual: bool = False) -> bool:
        if not (manual or self.auto):
            return False
        with self._lock:
            self._pending = reason
            if self.running:
                return True
            self.running = True
        threading.Thread(target=self._work, daemon=True).start()
        return True

    def _work(self) -> None:
        while True:
            with self._lock:
                reason, self._pending = self._pending, None
                if reason is None:
                    self.running = False
                    return
                self.reason = reason
            try:
                rec, model = learn(self.root, log=self._say, **self.paths)
                self.error = None
                if rec["deployed"] and self.on_model:
                    self.on_model(model)
            except Exception as e:
                self.error = f"{type(e).__name__}: {e}"
                self._say(f"학습 실패: {self.error}")
                traceback.print_exc()

    def snapshot(self) -> dict:
        hist = read_history(self.paths.get("history", HISTORY))
        return {"running": self.running, "auto": self.auto, "reason": self.reason, "error": self.error,
                "history": [{k: v for k, v in h.items() if k != "skipped"} for h in hist]}

    def _say(self, text: str) -> None:
        print(text, flush=True)
        if self.on_event:
            self.on_event(text)


def main() -> None:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    from pi.dashboard.server import drive_data_dir
    drive = drive_data_dir()
    ap = argparse.ArgumentParser(description="Retrain the fall model on every session + guardian feedback")
    ap.add_argument("root", nargs="?", default=str(drive / "sessions") if drive else "data/raw/sessions")
    ap.add_argument("--no-deploy", action="store_true", help="evaluate and keep a version, but don't replace the model")
    args = ap.parse_args()
    rec, _ = learn(args.root, deploy=not args.no_deploy)
    print("learning curve (training units -> recall / false alarm):")
    for c in rec["curve"]:
        print(f"  {c['train_units']:2d}  {_pct(c['recall']):>5}  {_pct(c['false_alarm']):>5}")
    if rec["skipped"]:
        print("skipped:", "; ".join(rec["skipped"]))


if __name__ == "__main__":
    main()
