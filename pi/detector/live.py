"""Live state decision: receivers -> recent window -> model -> state.

Every `hop_s` the last window of each connected receiver is resampled, cut
to exactly one window and classified. Receiver probabilities are averaged
into one room state, and `StateConfirmer` only changes the shown state after
the same label wins `confirm` decisions in a row. A fall is confirmed when it
wins `confirm_fall` of the last `fall_window` decisions (2 of 3), so a single
stray window doesn't raise an alert but the 3 s target still holds. A model
with `labels_from_proba` (the SVM) applies its own fall threshold.

Run: python -m pi.detector.live --model data/models/cnn_wifall.pt
Test without hardware: python -m pi.sim.fake_esp --wifall data/raw/wifall/WiFall --loop
"""
from __future__ import annotations

import argparse
import csv
import socket
import sys
import time
from collections import deque
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Callable

import numpy as np

from pi.common.frame import CsiRecording
from pi.config import (DEFAULT_DETECTOR, DEFAULT_INGEST, DEFAULT_RESAMPLE, DEFAULT_WINDOW, DetectorConfig,
                       IngestConfig, ResampleConfig, WindowConfig)
from pi.dsp.resample import resample
from pi.dsp.window import window_size
from pi.ingest.hello import HelloBroadcaster
from pi.ingest.server import IngestCore

DAILY = "daily"  # fall-or-everyday mode (no window model): anything that is not a fall
REBOOT_JUMP_S = 1.0  # ESP clock going back more than this: the receiver restarted


@dataclass
class Decision:
    t: float  # host time
    per_rx: dict[int, dict[str, float]]  # rx_id -> label -> probability
    probs: dict[str, float]  # averaged over receivers
    raw: str | None  # most likely label now, None if no receiver had a full window
    state: str | None  # confirmed state
    changed: bool = False
    infer_ms: float = 0.0
    skipped: dict[int, str] = field(default_factory=dict)  # rx_id -> why no window


def last_window(rec: CsiRecording, resample_cfg: ResampleConfig, window_cfg: WindowConfig) -> np.ndarray | str:
    """The most recent full window (n_samples, n_sub), or the reason there is none."""
    # a receiver that restarted (reflash, power) counts its ESP clock from 0 again: use only what came after
    back = np.flatnonzero(np.diff(rec.t) < -REBOOT_JUMP_S)
    start = back[-1] + 1 if len(back) else 0
    # UDP can reorder and a clip boundary can repeat a timestamp; resample needs strictly increasing t
    order = start + np.argsort(rec.t[start:], kind="stable")
    keep = order[np.concatenate([[True], np.diff(rec.t[order]) > 0])]
    if len(keep) < 2:
        return "warming up"
    if len(keep) < len(rec) or np.any(keep != np.arange(len(rec))):
        rec = CsiRecording(rec.rx_id, rec.t[keep], rec.csi[keep], rec.rssi[keep], rec.meta)
    r = resample(rec, resample_cfg)
    n, _ = window_size(resample_cfg.rate_hz, window_cfg)
    if len(r) < n:
        return "warming up"
    x = r.csi[-n:]
    if np.isnan(x.real).all(axis=1).mean() > window_cfg.max_gap_fraction:
        return "gap"
    return x


def _frames_since(st, now: float, seconds: float) -> tuple[np.ndarray, np.ndarray]:
    frames = [f for f in list(st.frames) if now - f.meta["host_t"] <= seconds]  # list(): one copy of the deque
    if not frames:
        return np.empty(0), np.empty((0, 0), np.complex64)
    # the ESP's own packet times, shifted onto the host clock (as load_session does offline): host receive
    # times jitter by tens of ms, which faked abrupt stops at 10 ms resolution (live `drop` ~0.4 s vs 2-5 s)
    dev, host = np.array([f.t for f in frames]), np.array([f.meta["host_t"] for f in frames])
    t = dev - np.median(dev - host)
    order = np.argsort(t, kind="stable")
    keep = order[np.concatenate([[True], np.diff(t[order]) > 0])]
    return t[keep], np.stack([frames[i].csi for i in keep])


class StateConfirmer:
    def __init__(self, confirm: int = 2, confirm_fall: int = 1, fall_window: int = 1):
        self.confirm, self.confirm_fall = confirm, confirm_fall
        self.state: str | None = None
        self._candidate: str | None = None
        self._count = 0
        self._recent: deque[str | None] = deque(maxlen=max(1, fall_window, confirm_fall))

    def reset(self) -> None:
        self.state, self._candidate, self._count = None, None, 0
        self._recent.clear()

    def force(self, label: str) -> bool:
        """Sets the state at once (an event-level fall decision already waited for the stillness)."""
        changed = label != self.state
        self.state, self._candidate, self._count = label, label, self.confirm
        return changed

    def update(self, label: str | None) -> bool:
        """Feeds one decision; returns True if the confirmed state changed."""
        self._recent.append(label)
        if label is None:
            self._candidate, self._count = None, 0
            return False
        if label == self._candidate:
            self._count += 1
        else:
            self._candidate, self._count = label, 1
        if label == "fall":
            ok = sum(x == "fall" for x in self._recent) >= self.confirm_fall
        else:
            ok = self._count >= self.confirm
        if label != self.state and ok:
            self.state = label
            return True
        return False


class LiveDetector:
    def __init__(self, model, core: IngestCore, cfg: DetectorConfig = DEFAULT_DETECTOR,
                 resample_cfg: ResampleConfig = DEFAULT_RESAMPLE, window_cfg: WindowConfig = DEFAULT_WINDOW,
                 fall_events=None):
        self.model, self.core, self.cfg = model, core, cfg
        # pi.models.feature.fall_event.LiveFallEvents: when given, only it decides falls
        self.fall_events = fall_events
        self.resample_cfg, self.window_cfg = resample_cfg, window_cfg
        self.confirmer = StateConfirmer(cfg.confirm, cfg.confirm_fall, cfg.fall_window)

    def _recent_frames(self, now: float) -> dict[int, tuple[np.ndarray, np.ndarray]]:
        seconds = self.fall_events.HISTORY_S
        return {rx: _frames_since(st, now, seconds) for rx, st in self.core.receivers.items() if st.connected}

    def decide(self, now: float) -> Decision:
        # a little extra history so the resampled grid still covers a full window
        recs = self.core.snapshot(self.window_cfg.length_s + 0.5, now)
        xs, rx_ids, skipped = [], [], {}
        for rx_id, rec in sorted(recs.items()):
            if not self.core.receivers[rx_id].connected:
                continue
            w = last_window(rec, self.resample_cfg, self.window_cfg)
            if isinstance(w, str):
                skipped[rx_id] = w
            else:
                xs.append(w)
                rx_ids.append(rx_id)

        per_rx, probs, raw, ms = {}, {}, None, 0.0
        if xs and self.model is None:  # only "fall or everyday life": the event detector decides falls
            per_rx = {rx: {DAILY: 1.0} for rx in rx_ids}
            raw = DAILY
        elif xs:
            t0 = time.perf_counter()
            p = np.concatenate([self.model.predict_proba(x[None]) for x in xs])  # receivers may differ in n_sub
            ms = (time.perf_counter() - t0) * 1000
            classes = [str(c) for c in self.model.classes]
            per_rx = {rx: dict(zip(classes, map(float, row))) for rx, row in zip(rx_ids, p)}
            mean = p.mean(axis=0)
            probs = dict(zip(classes, map(float, mean)))
            pick = getattr(self.model, "labels_from_proba", None)  # SVM: fall threshold, not plain argmax
            raw = str(pick(mean[None])[0]) if pick else classes[int(mean.argmax())]
        if self.fall_events is not None:
            if raw == "fall":
                raw = "moving"  # a single window can't tell a fall from walking; the event detector decides
            ev = self.fall_events.check(self._recent_frames(now), now)
            if ev:
                probs = dict(probs, fall_event=round(ev[2], 3))
                changed = self.confirmer.force("fall")
                return Decision(now, per_rx, probs, "fall", self.confirmer.state, changed, ms, skipped)
        if not per_rx and not skipped and self.confirmer.state is not None:
            self.confirmer.reset()  # every receiver is gone: the old state is no longer known
            return Decision(now, {}, {}, None, None, True, 0.0, {})
        changed = self.confirmer.update(raw)
        return Decision(now, per_rx, probs, raw, self.confirmer.state, changed, ms, skipped)


def load_model(path: str | Path | None):
    """SVM (.pkl from pi.models.feature.svm), CNN (.pt, needs torch), or None (fall-or-everyday mode)."""
    if path is None:
        return None
    if str(path).endswith(".pkl"):
        import pickle
        with open(path, "rb") as f:
            return pickle.load(f)  # ponytail: pickle runs code on load; only load models we trained
    from pi.models.deep.cnn import CnnClassifier
    return CnnClassifier.load(path)


def format_decision(d: Decision, t0: float) -> str:
    parts = [f"{d.t - t0:7.1f}s"]
    for rx, p in d.per_rx.items():
        best = max(p, key=p.get)
        parts.append(f"rx{rx} {best}({p[best]:.2f})")
    for rx, why in d.skipped.items():
        parts.append(f"rx{rx} {why}")
    if not d.per_rx and not d.skipped:
        parts.append("no receivers")
    state = d.state or "-"
    parts.append(f"=> {state.upper() if d.changed else state}  [{d.infer_ms:.0f}ms]")
    return " | ".join(parts)


def run(model, cfg: DetectorConfig = DEFAULT_DETECTOR, ingest_cfg: IngestConfig = DEFAULT_INGEST,
        on_decision: Callable[[Decision], None] | None = None, log_path: str | None = None,
        duration_s: float | None = None, on_status: Callable[[int, bool], None] | None = None,
        on_start: Callable[[IngestCore], None] | None = None,
        on_packet: Callable[[bytes, float], None] | None = None, fall_events=None) -> None:
    """Blocks until duration_s (or Ctrl+C). on_start receives the IngestCore so a
    viewer (the dashboard) can read receiver statistics; on_packet gets every raw
    datagram with its host time (the dashboard records sessions from it)."""
    def status(rx_id: int, connected: bool) -> None:
        print(f"[rx{rx_id}] {'connected' if connected else 'DISCONNECTED'}", flush=True)
        if on_status:
            on_status(rx_id, connected)

    core = IngestCore(ingest_cfg, on_status=status)
    if on_start:
        on_start(core)
    det = LiveDetector(model, core, cfg, fall_events=fall_events)
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 1 << 20)
    sock.bind(("0.0.0.0", ingest_cfg.port))
    sock.settimeout(0.05)
    hello = HelloBroadcaster(ingest_cfg.hello_interval_s) if ingest_cfg.hello_interval_s > 0 else None
    if hello:
        hello.start()
    log = open(log_path, "w", newline="", encoding="utf-8") if log_path else None
    writer = csv.writer(log) if log else None
    if writer:
        writer.writerow(["t_s", "raw", "state", "changed", "infer_ms", "probs", "per_rx"])
    print(f"listening on udp://0.0.0.0:{ingest_cfg.port}, deciding every {cfg.hop_s:g}s", flush=True)

    t0 = time.monotonic()
    next_decision = t0 + cfg.hop_s
    try:
        while duration_s is None or time.monotonic() - t0 < duration_s:
            try:
                data, addr = sock.recvfrom(2048)
                t_rx = time.monotonic()
                core.handle(data, t_rx, addr)
                if on_packet:
                    on_packet(data, t_rx)
            except socket.timeout:
                pass
            now = time.monotonic()
            if now < next_decision:
                continue
            next_decision += cfg.hop_s
            core.check(now)
            d = det.decide(now)
            print(format_decision(d, t0), flush=True)
            if writer:
                writer.writerow([round(now - t0, 3), d.raw or "", d.state or "", int(d.changed),
                                 round(d.infer_ms, 1), {k: round(v, 3) for k, v in d.probs.items()},
                                 {rx: max(p, key=p.get) for rx, p in d.per_rx.items()}])
            if on_decision:
                on_decision(d)
    except KeyboardInterrupt:
        pass
    finally:
        if hello:
            hello.stop()
        sock.close()
        if log:
            log.close()


def main() -> None:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser(description="Live state decision from ESP receivers")
    ap.add_argument("--model", default="data/models/cnn_wifall.pt", help="trained model (pi.models.deep.train)")
    ap.add_argument("--port", type=int, default=DEFAULT_INGEST.port)
    ap.add_argument("--hop", type=float, default=DEFAULT_DETECTOR.hop_s, help="seconds between decisions")
    ap.add_argument("--no-hello", action="store_true")
    ap.add_argument("--log", help="write every decision to this CSV")
    ap.add_argument("--duration", type=float, help="stop after this many seconds")
    args = ap.parse_args()

    model = load_model(args.model)
    ingest = IngestConfig(port=args.port, hello_interval_s=0 if args.no_hello else DEFAULT_INGEST.hello_interval_s)
    cfg = replace(DEFAULT_DETECTOR, hop_s=args.hop)
    run(model, cfg, ingest, log_path=args.log, duration_s=args.duration)


if __name__ == "__main__":
    main()
