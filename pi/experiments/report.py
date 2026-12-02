"""Result tables for the report: receiver fusion, and Wi-Fi vs camera per condition.

Table 1 (receiver fusion): fall recall and false-alarm rate of the event detector with every subset
of receivers (1, 2, 3), cross-validated by session (by round when there is only one session).
Target: with all 3 receivers, recall >= 90 % and false alarms <= half of the single-receiver mean.

Table 2 (conditions): each session is tested with a model trained on the base-condition sessions
other than itself; camera results (camera_baseline.py) are joined by session.

    python -m pi.experiments.report S108 S109 S110 ... --camera data/processed/experiments/camera.jsonl
Sessions may be given as folder names under --root.
"""
from __future__ import annotations

import argparse
import itertools
import json
import sys
from collections import defaultdict
from pathlib import Path

import numpy as np

DEFAULT_ROOT = "G:/내 드라이브/csi-guard-data/sessions"


def load(paths):
    from pi.models.feature import fall_event as fe
    out = {}
    for p in paths:
        meta = json.loads((Path(p) / "meta.json").read_text(encoding="utf-8"))
        ev = fe.session_events(p)
        out[Path(p).name] = {"condition": meta.get("condition", "base"), "subject": meta.get("subject", ""),
                             "x": np.stack([e.x for e in ev]), "y": np.array([e.label == "fall" for e in ev]),
                             "round": np.array([e.rnd for e in ev])}
    return out


def fusion_table(data, thr=0.5):
    from pi.models.feature import fall_event as fe
    x = np.concatenate([d["x"] for d in data.values()])
    y = np.concatenate([d["y"] for d in data.values()])
    groups = np.concatenate([[s] * len(d["y"]) for s, d in data.items()]) if len(data) > 1 \
        else next(iter(data.values()))["round"]
    per = len(fe.PER_RX)
    rows = []
    for k in (1, 2, 3):
        for combo in itertools.combinations(range(3), k):
            cols = [c * per + j for c in combo for j in range(per)]
            p = np.zeros(len(y))
            for g in np.unique(groups):
                te = groups == g
                if y[~te].sum() < 2:
                    continue
                p[te] = fe.FallEventModel().fit(x[~te][:, cols], y[~te]).proba(x[te][:, cols])
            hit = p >= thr
            rows.append({"receivers": "+".join("ABC"[c] for c in combo), "n": k,
                         "recall": float((hit & y).sum() / max(y.sum(), 1)),
                         "false_alarm": float((hit & ~y).sum() / max((~y).sum(), 1))})
    single = np.mean([r["false_alarm"] for r in rows if r["n"] == 1])
    full = next(r for r in rows if r["n"] == 3)
    target = {"single_mean_false_alarm": float(single), "fused_false_alarm": full["false_alarm"],
              "reduction": float(1 - full["false_alarm"] / single) if single else None,
              "met": bool(full["recall"] >= 0.9 and single and full["false_alarm"] <= single / 2)}
    return rows, target


def condition_table(data, camera, thr=0.5):
    from pi.models.feature import fall_event as fe
    rows = []
    base = [s for s, d in data.items() if d["condition"] == "base"]
    for s, d in data.items():
        train = [b for b in base if b != s]
        if not train:
            continue
        m = fe.FallEventModel().fit(np.concatenate([data[b]["x"] for b in train]),
                                    np.concatenate([data[b]["y"] for b in train]))
        hit = m.proba(d["x"]) >= thr
        cam = camera.get(s, {})
        rows.append({"session": s, "condition": d["condition"], "falls": int(d["y"].sum()),
                     "wifi_detected": int((hit & d["y"]).sum()), "wifi_false_alarms": int((hit & ~d["y"]).sum()),
                     "non_fall_events": int((~d["y"]).sum()),
                     "camera_detected": cam.get("camera_detected"), "camera_false_alarms": cam.get("camera_false_alarms"),
                     "camera_person_visible": cam.get("person_visible")})
    by = defaultdict(lambda: defaultdict(float))
    for r in rows:
        b = by[r["condition"]]
        for k in ("falls", "wifi_detected", "wifi_false_alarms", "non_fall_events"):
            b[k] += r[k]
        if r["camera_detected"] is not None:
            b["camera_falls"] += r["falls"]
            b["camera_detected"] += r["camera_detected"]
    return rows, {c: dict(v) for c, v in by.items()}


def main() -> None:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser(description="Receiver-fusion and condition tables")
    ap.add_argument("sessions", nargs="+")
    ap.add_argument("--root", default=DEFAULT_ROOT)
    ap.add_argument("--camera", help="camera_baseline jsonl")
    ap.add_argument("--threshold", type=float, default=0.5)
    ap.add_argument("--out", default="data/processed/experiments/report.json")
    args = ap.parse_args()
    paths = [s if Path(s).exists() else str(Path(args.root) / s) for s in args.sessions]
    data = load(paths)
    camera = {}
    if args.camera and Path(args.camera).exists():
        for line in Path(args.camera).read_text(encoding="utf-8").splitlines():
            if line.strip():
                r = json.loads(line)
                camera[r["session"]] = r

    fusion, target = fusion_table(data, args.threshold)
    print(f"Table 1. receiver fusion (threshold {args.threshold})")
    print("receivers  recall  false alarm")
    for r in fusion:
        print(f"{r['receivers']:9s}  {r['recall']:6.0%}  {r['false_alarm']:10.0%}")
    red = target["reduction"]
    print(f"single-receiver mean false alarm {target['single_mean_false_alarm']:.0%} -> 3 receivers "
          f"{target['fused_false_alarm']:.0%} ({red:.0%} lower)" if red is not None else "")
    print("target (recall >= 90 %, false alarm <= half of single):", "MET" if target["met"] else "not met")

    cond_rows, cond = condition_table(data, camera, args.threshold)
    if cond_rows:
        print("\nTable 2. per condition (model trained on the other base sessions)")
        print("condition   falls  Wi-Fi detected  Wi-Fi false alarm   camera detected")
        for c, v in cond.items():
            cam = f"{v['camera_detected']:.0f}/{v['camera_falls']:.0f}" if v.get("camera_falls") else "-"
            print(f"{c:10s} {v['falls']:5.0f}  {v['wifi_detected']:6.0f}/{v['falls']:.0f}  "
                  f"{v['wifi_false_alarms']:6.0f}/{v['non_fall_events']:.0f}          {cam}")
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps({"fusion": fusion, "target": target, "conditions": cond, "sessions": cond_rows},
                              indent=2, ensure_ascii=False), encoding="utf-8")
    print("\nsaved", out)


if __name__ == "__main__":
    main()
