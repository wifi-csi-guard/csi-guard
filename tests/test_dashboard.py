import json
import urllib.request

import numpy as np

from pi.config import DashboardConfig, IngestConfig
from pi.dashboard.server import start_http
from pi.dashboard.state import AlertManager, DashboardState
from pi.detector.live import Decision
from pi.ingest.server import IngestCore
from protocol.codec import CsiFlags, CsiPacket, encode


class Clock:
    def __init__(self):
        self.t = 100.0

    def __call__(self):
        return self.t


def decision(t, state, changed, raw=None, per_rx=None):
    return Decision(t=t, per_rx=per_rx or {}, probs={"fall": 0.8, "still": 0.2} if state else {},
                    raw=raw or state, state=state, changed=changed, infer_ms=3.0)


def test_alert_cooldown_and_ack():
    sent = []
    a = AlertManager(cooldown_s=60, notifiers=[sent.append, lambda e: 1 / 0])  # broken notifier is ignored
    assert a.on_state("still", 0) is None
    assert a.on_state("fall", 10) is not None and a.active
    assert a.on_state("fall", 50) is None  # within cooldown
    a.acknowledge()
    assert a.active is None
    assert a.on_state("fall", 71) is not None
    assert len(sent) == 2


def test_state_snapshot_tracks_history_events_and_receivers():
    clock = Clock()
    s = DashboardState(DashboardConfig(history_s=5, alert_cooldown_s=60), clock=clock)
    core = IngestCore(IngestConfig())
    s.attach(core)
    for i in range(50):
        core.handle(encode(CsiPacket(rx_id=2, seq=i, esp_time_us=i * 10_000, rssi=-41, csi=[0, 5] * 3,
                                     flags=CsiFlags.VALID)), now=100 + i * 0.01)
    s.on_status(2, True)
    for k, (st, ch) in enumerate([("moving", True), ("moving", False), ("fall", True)]):
        clock.t = 101.0 + k
        s.on_decision(decision(clock.t, st, ch, per_rx={2: {"fall": 0.7, "moving": 0.3}}))
    clock.t = 110.0
    s.on_decision(decision(110.0, "fall", False))
    snap = s.snapshot()
    assert snap["state"] == "fall" and snap["since"] == 7.0
    assert [h["t"] for h in snap["history"]] == [3.0, 10.0]  # older than 5 s dropped, except the one covering the left edge
    assert [e["kind"] for e in snap["events"]] == ["alert", "state", "state", "rx"]  # newest first
    assert snap["alert"]["t"] == 3.0
    rx = snap["receivers"][0]
    assert rx["rx_id"] == 2 and rx["rssi"] == -41 and rx["n_sub"] == 3 and rx["connected"]
    s.acknowledge()
    assert s.snapshot()["alert"] is None and s.snapshot()["events"][0]["kind"] == "ack"
    json.dumps(s.snapshot())  # must be JSON-serializable


def test_http_endpoints():
    s = DashboardState()
    s.on_decision(decision(s.clock(), "fall", True))
    httpd = start_http(s, 0, host="127.0.0.1")
    base = f"http://127.0.0.1:{httpd.server_address[1]}"
    try:
        page = urllib.request.urlopen(base + "/").read().decode("utf-8")
        assert "WiFi Care" in page
        state = json.loads(urllib.request.urlopen(base + "/api/state").read().decode("utf-8"))
        assert state["state"] == "fall" and state["alert"]["text"] == "낙상 감지"
        urllib.request.urlopen(urllib.request.Request(base + "/api/ack", method="POST"))
        assert json.loads(urllib.request.urlopen(base + "/api/state").read())["alert"] is None
    finally:
        httpd.shutdown()
