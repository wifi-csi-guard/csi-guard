import json
import urllib.error
import urllib.request

import pytest

from pi.collect.session import load_session
from pi.dashboard.collect import CollectController, CollectError
from pi.dashboard.server import start_http
from pi.dashboard.state import DashboardState
from protocol.codec import CsiFlags, CsiPacket, encode


class Clock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t


def pkt(rx, i, esp_t0_us=5_000_000):
    return encode(CsiPacket(rx_id=rx, seq=i, esp_time_us=esp_t0_us + i * 10_000, rssi=-35,
                            csi=[0, 10] * 6, flags=CsiFlags.VALID))


FORM = {"session": "S101", "subject": "A", "layout": "L1", "band": "5g", "condition": "dark", "note": "test"}


def test_dashboard_session_is_a_normal_collection_session(tmp_path):
    clock, events = Clock(), []
    c = CollectController(tmp_path / "sessions", tmp_path / "sessions.csv", clock=clock, on_event=events.append)
    assert c.snapshot()["next_session"] == "S101"
    c.start(dict(FORM, plan="moving:2,fall:1,still:2"))
    for i in range(600):  # 6 s of two receivers at 100 /s, plan advanced by the ticker
        clock.t = 1000.0 + i / 100
        if i == 250:  # 2.5 s: second step (fall), 0.5 s into it; the page builds its instructions from items
            p = c.snapshot()["plan"]
            assert (p["step"], p["label"], p["in_step_s"], p["left_s"], p["next"], p["total_s"]) == (2, "fall", 0.5, 0.5, "still", 5.0)
            assert [s["label"] for s in p["items"]] == ["moving", "fall", "still"]
        if i == 520:
            c.set_label("empty")  # a button press overrides the plan from 5.2 s
        c.on_packet(pkt(1, i), clock.t)
        c.on_packet(pkt(2, i, esp_t0_us=9_000_000), clock.t)
        if i % 10 == 0:
            c.tick()
    snap = c.snapshot()
    assert snap["recording"] and snap["label"] == "empty" and snap["condition"] == "dark"
    assert {r["rx_id"]: r["frames"] for r in snap["receivers"]} == {1: 600, 2: 600}
    assert snap["plan"]["done"]
    clock.t = 1006.0
    saved = c.stop()
    assert saved["receivers"] == [1, 2] and saved["packets"] == 1200 and saved["condition"] == "dark"

    s = load_session(tmp_path / "sessions" / "S101")
    labels = [(round(a, 1), round(b, 1), lab) for a, b, lab in s.labels]
    assert labels == [(0.0, 2.0, "moving"), (2.0, 3.0, "fall"), (3.0, 5.0, "still"), (5.2, 6.0, "empty")]
    assert len(s.recordings[1]) == 600
    meta = json.loads((tmp_path / "sessions" / "S101" / "meta.json").read_text(encoding="utf-8"))
    assert meta["condition"] == "dark" and meta["source"] == "dashboard"
    row = (tmp_path / "sessions.csv").read_text(encoding="utf-8").splitlines()[1]
    assert row.startswith("S101,") and row.endswith(",A,[dark] test")
    assert any("수집 시작" in e for e in events) and any("수집 저장" in e for e in events)
    assert not any(e.startswith("  다음") for e in events)  # countdowns stay on screen only
    snap = c.snapshot()
    assert not snap["recording"] and snap["recent"][0]["session"] == "S101" and snap["next_session"] == "S102"


@pytest.mark.parametrize("form, status", [
    (dict(FORM, session="../x"), 400),
    (dict(FORM, session=""), 400),
    (dict(FORM, subject=""), 400),
    (dict(FORM, condition="sunny"), 400),
    (dict(FORM, plan="walk:10"), 400),
])
def test_start_rejects_bad_input(tmp_path, form, status):
    c = CollectController(tmp_path, None)
    with pytest.raises(CollectError) as e:
        c.start(form)
    assert e.value.status == status
    assert not any(tmp_path.iterdir())  # nothing created


def test_start_twice_existing_session_and_idle_requests(tmp_path):
    c = CollectController(tmp_path, None)
    with pytest.raises(CollectError) as e:
        c.set_label("fall")
    assert e.value.status == 409
    c.start(FORM)
    with pytest.raises(CollectError) as e:
        c.start(dict(FORM, session="S102"))
    assert e.value.status == 409
    with pytest.raises(CollectError) as e:
        c.set_label("walking")
    assert e.value.status == 400
    c.stop()
    with pytest.raises(CollectError) as e:
        c.start(FORM)  # S101 folder exists now
    assert e.value.status == 409
    assert c.close() is None  # nothing running


def test_http_collect_endpoints(tmp_path):
    state = DashboardState()
    c = CollectController(tmp_path / "sessions", tmp_path / "sessions.csv", on_event=state.add_event)
    httpd = start_http(state, 0, host="127.0.0.1", collect=c)
    base = f"http://127.0.0.1:{httpd.server_address[1]}"

    def post(path, body):
        req = urllib.request.Request(base + path, data=json.dumps(body).encode(), method="POST",
                                     headers={"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req) as r:
                return r.status, json.loads(r.read())
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read())

    try:
        assert post("/api/collect/start", dict(FORM, session="../x"))[0] == 400
        assert post("/api/collect/start", FORM) == (200, {"session": "S101"})
        assert post("/api/collect/label", {"label": "fall"}) == (200, {})
        snap = json.loads(urllib.request.urlopen(base + "/api/state?t=1").read())  # a query string is ignored
        assert snap["collect"]["recording"] and snap["collect"]["label"] == "fall"
        assert "WiFi Care" in urllib.request.urlopen(base + "/?v=2").read().decode("utf-8")
        assert json.loads(urllib.request.urlopen(base + "/api/csi").read()) == {"rx": {}}  # no detector attached
        assert any("수집 시작" in e["text"] for e in snap["events"])
        status, saved = post("/api/collect/stop", {})
        assert status == 200 and saved["session"] == "S101"
        assert post("/api/collect/stop", {})[0] == 409
    finally:
        httpd.shutdown()


def test_csi_preview_bins_amplitude_per_receiver():
    import base64

    import numpy as np

    from pi.config import IngestConfig
    from pi.dashboard.csi_preview import preview
    from pi.ingest.server import IngestCore

    core = IngestCore(IngestConfig())
    assert preview(core, 0.0) == {"rx": {}}
    for i in range(1000):  # 10 s at 100 /s; rx 1 still, rx 2 changes in the last 2 s
        now = 100.0 + i / 100
        core.handle(encode(CsiPacket(rx_id=1, seq=i, esp_time_us=i * 10_000, rssi=-40,
                                     csi=[0, 10] * 60, flags=CsiFlags.VALID)), now)
        amp = 10 + (5 * (i % 2) if i >= 800 else 0)
        core.handle(encode(CsiPacket(rx_id=2, seq=i, esp_time_us=i * 10_000, rssi=-40,
                                     csi=[0, amp] * 60, flags=CsiFlags.VALID)), now)
    p = preview(core, now=109.99, seconds=10, rate_hz=20, max_cols=48)["rx"]
    assert set(p) == {"1", "2"}
    r1, r2 = p["1"], p["2"]
    assert (r1["rows"], r1["cols"], r1["n_sub"]) == (200, 30, 60)  # 60 subcarriers -> groups of 2
    img = np.frombuffer(base64.b64decode(r1["img"]), np.uint8).reshape(200, 30)
    assert (img[1:] > 0).all()  # every bin has data
    still = [m for m in r1["motion"] if m is not None]
    moving_end = [m for m in r2["motion"][-30:] if m is not None]
    assert max(still) < 0.01 and min(moving_end) > 0.1
    json.dumps(p)

    lines = preview(core, now=109.99, seconds=20, rate_hz=20, with_img=False)["rx"]["2"]  # status tab
    assert "img" not in lines and lines["rows"] == 400 and len(lines["motion"]) == 400
    assert lines["motion"][-1] == r2["motion"][-1]


def test_sessions_default_to_the_drive_team_folder(tmp_path, monkeypatch):
    from pi.dashboard.server import drive_data_dir

    monkeypatch.setenv("CSI_GUARD_DATA", str(tmp_path))
    assert drive_data_dir() == tmp_path
    snap = CollectController(tmp_path / "sessions", None, synced=True).snapshot()
    assert snap["root"] == str(tmp_path / "sessions") and snap["synced"]
    assert not CollectController(tmp_path, None).snapshot()["synced"]
