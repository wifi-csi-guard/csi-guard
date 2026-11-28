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

    def on_state(self, state: str | None, t: float) -> dict | None:
        if state != "fall":
            return None
        if self.last_alert is not None and t - self.last_alert < self.cooldown_s:
            return None
        self.last_alert = t
        event = {"t": t, "kind": "alert", "text": "낙상 감지"}
        self.active = event
        for notify in self.notifiers:
            try:
                notify(event)
            except Exception as e:  # a broken notifier must not stop detection
                print(f"notifier failed: {e!r}", flush=True)
        return event

    def acknowledge(self) -> None:
        self.active = None


class DashboardState:
    def __init__(self, cfg: DashboardConfig = DEFAULT_DASHBOARD, notifiers: list[Notifier] | None = None,
                 clock: Callable[[], float] = time.monotonic):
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

    # --- inputs (detector thread) ---
    def attach(self, core) -> None:
        self.core = core

    def on_status(self, rx_id: int, connected: bool) -> None:
        with self._lock:
            self._event("rx", f"수신기 {rx_id} {'연결' if connected else '끊김'}", rx_id=rx_id, ok=connected)

    def on_decision(self, d: Decision) -> None:
        with self._lock:
            self._last = d
            self._history.append({"t": self._rel(d.t), "state": d.state, "raw": d.raw})
            # keep one entry older than the window so the timeline knows the state at its left edge
            while len(self._history) > 1 and self._rel(d.t) - self._history[1]["t"] > self.cfg.history_s:
                self._history.popleft()
            if d.changed:
                self._state_since = d.t
                self._event("state", f"상태: {d.state or '알 수 없음'}", state=d.state)
                alert = self.alerts.on_state(d.state, d.t)
                if alert:
                    self._event("alert", alert["text"])
            self._update_rates(d.t)

    def add_event(self, text: str, kind: str = "collect") -> None:
        """For other parts of the dashboard (data collection) to write to the event log."""
        with self._lock:
            self._event(kind, text)

    def acknowledge(self) -> None:
        with self._lock:
            if self.alerts.active:
                self.alerts.acknowledge()
                self._event("ack", "알림 확인")

    # --- output (HTTP thread) ---
    def snapshot(self) -> dict:
        with self._lock:
            now = self.clock()
            d = self._last
            return {
                "now": round(self._rel(now), 1),
                "state": d.state if d else None,
                "since": round(now - self._state_since, 1) if d and d.state and self._state_since else None,
                "raw": d.raw if d else None,
                "probs": d.probs if d else {},
                "infer_ms": round(d.infer_ms, 1) if d else None,
                "receivers": self._receivers(d, now),
                "history": list(self._history),
                "events": list(self._events)[::-1],
                "alert": dict(self.alerts.active, t=round(self._rel(self.alerts.active["t"]), 1))
                if self.alerts.active else None,
            }

    # --- helpers (lock held) ---
    def _rel(self, t: float) -> float:
        return t - self.t0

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
