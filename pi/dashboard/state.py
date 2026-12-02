"""Everything the dashboard shows, kept in one thread-safe place.

The live detector thread pushes decisions and connect/disconnect events in;
the HTTP thread reads `snapshot()` as JSON. Nothing here depends on the data
source, so fake and real ESPs look the same.
"""
from __future__ import annotations

import threading
import time
from collections import deque
from typing import Callable

import numpy as np

from pi.config import DEFAULT_DASHBOARD, DashboardConfig
from pi.detector.live import Decision

Notifier = Callable[[dict], None]  # gets an alert event; e.g. print, later a phone message


class AlertManager:
    """Fall alerts with re-alert suppression: one alert per cooldown window."""

    def __init__(self, cooldown_s: float, notifiers: list[Notifier] | None = None):
        self.cooldown_s = cooldown_s
        self.notifiers = list(notifiers or [])
        self.last_alert: float | None = None
        self.active: dict | None = None  # shown until acknowledged
        self.count = 0

    def on_state(self, state: str | None, t: float, confidence: float | None = None) -> dict | None:
        if state != "fall":
            return None
        if self.last_alert is not None and t - self.last_alert < self.cooldown_s:
            return None
        self.last_alert = t
        self.count += 1
        event = {"id": self.count, "t": t, "kind": "alert", "text": "낙상 감지", "confidence": confidence,
                 "wall": time.strftime("%Y-%m-%d %H:%M:%S"), "action": None}
        self.active = event
        event["notified"] = True
        for notify in self.notifiers:
            try:
                notify(event)
            except Exception as e:  # a broken notifier must not stop detection
                event["notified"] = False
                print(f"notifier failed: {e!r}", flush=True)
        return event

    def acknowledge(self) -> None:
        self.active = None


class DashboardState:
    def __init__(self, cfg: DashboardConfig = DEFAULT_DASHBOARD, notifiers: list[Notifier] | None = None,
                 clock: Callable[[], float] = time.monotonic, records_path: str | None = None):
        self.cfg = cfg
        self.clock = clock
        self.t0 = clock()
        self.core = None  # IngestCore, set by attach()
        self.alerts = AlertManager(cfg.alert_cooldown_s, notifiers)
        self._lock = threading.Lock()
        self._history: deque[dict] = deque()
        self._events: deque[dict] = deque(maxlen=cfg.max_events)
        self._last: Decision | None = None
        self._state_since: float | None = None
        self._rate_prev: dict[int, tuple[float, int]] = {}
        self._rates: dict[int, float] = {}
        # every fall alert and what the guardian did with it (confirmed / false_alarm): kept as feedback
        self.records_path = records_path
        self._records: deque[dict] = deque(maxlen=50)
        self.devices = None  # pi.dashboard.devices.Devices: registration, calibration, presence
        self.fall_events = None  # LiveFallEvents, for its counters on the device screen
        self.learner = None  # pi.models.feature.learn.Learner
        self.ble = None  # pi.dashboard.ble_setup.BleJob: receivers' Wi-Fi over Bluetooth

    # --- inputs (detector thread) ---
    def attach(self, core) -> None:
        self.core = core

    def on_status(self, rx_id: int, connected: bool) -> None:
        with self._lock:
            self._event("rx", f"수신기 {rx_id} {'연결' if connected else '끊김'}", rx_id=rx_id, ok=connected)

    def on_decision(self, d: Decision) -> None:
        if self.devices:  # outside the lock: it reports calibration results through add_event
            self.devices.tick(self.core, d.t, fall=d.state == "fall")
        with self._lock:
            self._last = d
            self._history.append({"t": self._rel(d.t), "state": d.state, "raw": d.raw})
            # keep one entry older than the window so the timeline knows the state at its left edge
            while len(self._history) > 1 and self._rel(d.t) - self._history[1]["t"] > self.cfg.history_s:
                self._history.popleft()
            if d.changed:
                self._state_since = d.t
                self._event("state", f"상태: {d.state or '알 수 없음'}", state=d.state)
                alert = self.alerts.on_state(d.state, d.t, d.probs.get("fall_event"))
                if alert:
                    x = getattr(self.fall_events, "last_x", None)  # saved with the guardian's answer -> training data
                    if x is not None:
                        alert["x"] = [None if not np.isfinite(v) else round(float(v), 5) for v in x]
                    self._event("alert", alert["text"] + ("" if alert["notified"] else " (휴대폰 알림 실패)"))
                    self._records.append(alert)
            self._update_rates(d.t)

    def add_event(self, text: str, kind: str = "collect") -> None:
        """For other parts of the dashboard (data collection) to write to the event log."""
        with self._lock:
            self._event(kind, text)

    def acknowledge(self, action: str | None = None, alert_id: int | None = None) -> None:
        """Guardian's answer: "confirmed" (real fall, help sent), "false_alarm", or None (just dismiss).
        alert_id changes an earlier record (the detection history), else the active alert."""
        names = {"confirmed": "응급 확인", "false_alarm": "오탐지", None: "알림 확인"}
        with self._lock:
            target = next((r for r in self._records if r["id"] == alert_id), None) if alert_id else self.alerts.active
            if target is None:
                return
            if action is not None:
                target["action"] = action
                self._save(target)
            if target is self.alerts.active:
                self.alerts.acknowledge()
            self._event("ack", f"{names.get(action, action)} (낙상 #{target['id']})")

    # --- output (HTTP thread) ---
    def snapshot(self) -> dict:
        now = self.clock()
        extra = {}
        if self.devices:
            dev = self.devices.snapshot(self.core, now, self._last.state if self._last else None)
            fe = self.fall_events
            extra = {"devices": dev["devices"], "presence": dev["presence"], "engine": {
                "presence": {"ticks": dev["ticks"], "skips": dev["skips"], "timeout_s": dev["presence_timeout_s"]},
                "fall": {"loaded": fe is not None, "judged": fe.judged if fe else 0, "waiting": fe.waiting if fe else 0,
                         "threshold": fe.model.threshold if fe else None,
                         "recent": list(getattr(fe, "recent", ())) if fe else []}}}
        if self.core is not None:
            rs = list(self.core.receivers.values())
            extra["ingest"] = {"frames": sum(r.csi_count for r in rs), "decode_errors": self.core.decode_errors,
                               "dropped": sum(r.invalid_count for r in rs), "lost": sum(r.lost_count for r in rs),
                               "connected": sum(r.connected for r in rs), "receivers": len(rs)}
        with self._lock:
            d = self._last
            return extra | {
                "now": round(self._rel(now), 1),
                "state": d.state if d else None,
                "since": round(now - self._state_since, 1) if d and d.state and self._state_since else None,
                "raw": d.raw if d else None,
                "probs": d.probs if d else {},
                "infer_ms": round(d.infer_ms, 1) if d else None,
                "receivers": self._receivers(d, now),
                "history": list(self._history),
                "events": list(self._events)[::-1],
                "alert": {k: v for k, v in self.alerts.active.items() if k != "x"}
                | {"t": round(self._rel(self.alerts.active["t"]), 1)} if self.alerts.active else None,
                "detections": [{k: v for k, v in r.items() if k != "x"} | {"t": round(self._rel(r["t"]), 1)}
                               for r in reversed(self._records)],
            }

    # --- helpers (lock held) ---
    def _rel(self, t: float) -> float:
        return t - self.t0

    def _save(self, record: dict) -> None:  # one line per guardian decision; the last line per id wins
        if self.records_path:
            import json
            from pathlib import Path
            p = Path(self.records_path)
            p.parent.mkdir(parents=True, exist_ok=True)
            with open(p, "a", encoding="utf-8") as f:
                keys = ("id", "wall", "confidence", "action", "x")  # x: the event's features (pi.models.feature.learn)
                f.write(json.dumps({k: record[k] for k in keys if k in record}, ensure_ascii=False) + "\n")

    def _event(self, kind: str, text: str, **extra) -> None:
        self._events.append({"t": round(self._rel(self.clock()), 1), "kind": kind, "text": text, **extra})

    def _update_rates(self, now: float) -> None:
        if self.core is None:
            return
        for rx_id, st in list(self.core.receivers.items()):
            prev = self._rate_prev.get(rx_id)
            if prev and now > prev[0]:
                self._rates[rx_id] = (st.csi_count - prev[1]) / (now - prev[0])
            self._rate_prev[rx_id] = (now, st.csi_count)

    def _receivers(self, d: Decision | None, now: float) -> list[dict]:
        if self.core is None:
            return []
        out = []
        for rx_id, st in sorted(list(self.core.receivers.items())):
            frames = st.frames
            last = frames[-1] if frames else None
            probs = d.per_rx.get(rx_id) if d else None
            out.append({
                "rx_id": rx_id,
                "connected": st.connected,
                "last_seen_s": round(now - st.last_seen, 1),
                "rate": round(self._rates.get(rx_id, 0.0), 1),
                "lost": st.lost_count,
                "invalid": st.invalid_count,
                "rssi": None if last is None else round(float(last.rssi)),
                "n_sub": None if last is None else last.n_sub,
                "label": max(probs, key=probs.get) if probs else None,
                "note": (d.skipped.get(rx_id) if d else None),
            })
        return out
