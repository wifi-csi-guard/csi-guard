"""Replay simulation: run recorded sessions through the live detector exactly as the dashboard does.

Packets from packets.bin go into IngestCore at their recorded receive times, and LiveDetector with
the event fall detector decides every `hop_s`, on a simulated clock (no UDP, faster than real
time). This checks, before any live test:
- the live code path finds the same falls as the offline evaluation (agreement)
- falls detected / false alarms on the session labels
- alert delay: alert time - end of the fall event (processing + stillness wait), and - the cue

    python -m pi.experiments.replay_check "G:/.../sessions/S108" [more sessions] [--model data/models/fall_event.pkl]
"""
from __future__ import annotations

import argparse
import json
import pickle
import sys
from pathlib import Path

import numpy as np

from pi.experiments import score


def replay(path: str | Path, model, hop_s: float = 1.0) -> list[dict]:
    """Alerts the live detector raises while the session is replayed: [{t, start, end, p}]."""
    from pi.collect.session import read_packets
    from pi.config import IngestConfig
    from pi.detector.live import LiveDetector
    from pi.ingest.server import IngestCore
    from pi.models.feature.fall_event import LiveFallEvents

    core = IngestCore(IngestConfig())
    det = LiveDetector(None, core, fall_events=LiveFallEvents(model))
    alerts, next_t = [], None
    for host_s, data in sorted(read_packets(Path(path) / "packets.bin"), key=lambda p: p[0]):
        if next_t is None:
            next_t = host_s + hop_s
        while host_s >= next_t:
            core.check(next_t)
            d = det.decide(next_t)
            if d.raw == "fall":
                ev = det.fall_events  # the event that fired is the one just judged
                alerts.append({"t": round(next_t, 2), "end": round(ev.done_until, 2), "p": d.probs.get("fall_event")})
            next_t += hop_s
        core.handle(data, host_s)
    return alerts


def check(path: str | Path, model) -> dict:
    from pi.collect.session import read_labels
    from pi.models.feature import fall_event as fe

    falls = [(a, b) for a, b, lab in read_labels(Path(path) / "labels.csv") if lab == "fall"]
    alerts = replay(path, model)
    hit, fa = score([a["end"] for a in alerts], falls)
    offline = [e.end for e in fe.session_events(path) if model.proba(e.x)[0] >= model.threshold]
    agree = sum(any(abs(a["end"] - t) <= 1.5 for t in offline) for a in alerts)
    delays_end = [a["t"] - a["end"] for a in alerts]
    delays_cue = [a["t"] - s for a in alerts for s, e in falls if s - 0.5 <= a["end"] <= e + 3.5]
    return {"session": Path(path).name, "falls": len(falls), "detected": hit, "false_alarms": fa,
            "alerts": len(alerts), "offline_alerts": len(offline),
            "agreement": round(agree / max(len(alerts), len(offline), 1), 3),
            "delay_after_event_s": round(float(np.median(delays_end)), 2) if delays_end else None,
            "delay_after_cue_s": round(float(np.median(delays_cue)), 2) if delays_cue else None}


def main() -> None:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser(description="Replay sessions through the live detector")
    ap.add_argument("sessions", nargs="+")
    ap.add_argument("--model", default="data/models/fall_event.pkl")
    ap.add_argument("--out", default="data/processed/experiments/replay.json")
    args = ap.parse_args()
    with open(args.model, "rb") as f:
        model = pickle.load(f)  # ponytail: pickle runs code; only our own models
    rows = []
    for p in args.sessions:
        r = check(p, model)
        rows.append(r)
        print(json.dumps(r, ensure_ascii=False))
    Path(args.out).parent.mkdir(parents=True, exist_ok=True)
    Path(args.out).write_text(json.dumps(rows, indent=2, ensure_ascii=False), encoding="utf-8")


if __name__ == "__main__":
    main()
