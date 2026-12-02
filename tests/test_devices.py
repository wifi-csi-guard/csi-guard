import json
import urllib.error
import urllib.request

import numpy as np
import pytest

from pi.common.frame import CsiFrame
from pi.dashboard.devices import DeviceError, Devices
from pi.dashboard.server import start_http
from pi.dashboard.state import DashboardState
from pi.ingest.server import ReceiverStatus
from pi.models.feature.fall_event import FallEventModel, LiveFallEvents

RNG = np.random.default_rng(0)
GAIN = RNG.uniform(1, 2, 64)
PHASE = RNG.uniform(0, 2 * np.pi, 64)


class Core:  # the part of IngestCore that Devices reads
    def __init__(self):
        self.receivers = {1: ReceiverStatus(rx_id=1)}
        self.decode_errors = 0

    def feed(self, t0, t1, moving):
        st = self.receivers[1]
        for t in np.arange(t0, t1, 0.01):
            wob = 1 + (0.3 * np.sin(2 * np.pi * 1.5 * t + PHASE) if moving else 0.003 * RNG.standard_normal(64))
            st.frames.append(CsiFrame(1, t, (GAIN * wob).astype(np.complex64), rssi=-50.0, channel=36, bandwidth_mhz=20,
                                      meta={"host_t": t, "noise_floor": -92}))
        while st.frames and t1 - st.frames[0].meta["host_t"] > 3:
            st.frames.popleft()


def run(dev, core, t0, t1, moving=False, fall=False):
    for t in np.arange(t0, t1, 1.0):
        core.feed(t, t + 1.0, moving)
        dev.tick(core, t + 1.0, fall=fall)


def test_add_calibrates_then_presence_follows_motion(tmp_path):
    seeded, said = [], []
    core = Core()
    dev = Devices(tmp_path / "devices.json", on_calibrated=lambda rx, b: seeded.append((rx, b)), on_event=said.append,
                  calibration_s=10, presence_timeout_s=5, required=1)
    assert dev.snapshot(core, 0, None)["devices"][0]["status"] == "new"  # seen over Wi-Fi, not registered yet
    assert dev.snapshot(core, 0, None)["presence"]["state"] == "waiting"
    dev.add(1, " 수신기 A ", "거실", now=0.0)
    assert dev.snapshot(core, 0.0, None)["devices"][0]["status"] == "online"  # registering doesn't calibrate
    dev.calibrate(None, now=0.0, core=core)
    snap = dev.snapshot(core, 4.0, None)["devices"][0]
    assert snap["status"] == "calibrating" and snap["name"] == "수신기 A" and snap["cal_left_s"] == 6.0

    run(dev, core, 0, 11)  # empty room
    c = json.loads((tmp_path / "devices.json").read_text(encoding="utf-8"))["1"]["calibration"]
    assert seeded == [(1, c["motion_base"])] and not c["moved"] and c["base_rssi"] == -50 and c["noise_floor"] == -92
    assert c["threshold"] == pytest.approx(3 * c["motion_base"], rel=1e-3)
    assert "캘리브레이션 완료" in said[-1]
    assert dev.snapshot(core, 11, None)["presence"]["state"] == "absent"

    run(dev, core, 11, 14, moving=True)
    assert dev.snapshot(core, 14, None)["presence"]["state"] == "present"
    run(dev, core, 14, 22)  # still for longer than the timeout
    assert dev.snapshot(core, 22, None)["presence"]["state"] == "absent"
    assert dev.snapshot(core, 22, "fall")["presence"]["state"] == "present"  # lying after a fall is not "left"
    assert Devices(tmp_path / "devices.json").devices[1]["name"] == "수신기 A"  # kept across restarts


def test_bad_requests_are_refused(tmp_path):
    dev = Devices(tmp_path / "d.json")
    for args in [(0, "a", "b"), ("x", "a", "b"), (1, "", "b"), (1, "a", "b" * 21)]:
        with pytest.raises(DeviceError):
            dev.add(*args, now=0)
    with pytest.raises(DeviceError):
        dev.remove(1)
    with pytest.raises(DeviceError):
        dev.calibrate(None, 0)  # nothing registered


def test_calibration_seeds_the_fall_detector_baseline():
    live = LiveFallEvents(FallEventModel())
    live.set_baseline(1, 0.03)
    assert list(live._quiet[1]) == [0.03] * live.WARMUP_CALLS  # no warm-up wait for this receiver


def test_device_endpoints(tmp_path):
    state = DashboardState()
    state.attach(Core())
    state.devices = Devices(tmp_path / "d.json", on_event=state.add_event)
    httpd = start_http(state, 0, host="127.0.0.1")
    base = f"http://127.0.0.1:{httpd.server_address[1]}"

    def post(path, body):
        req = urllib.request.Request(base + path, json.dumps(body).encode(), {"Content-Type": "application/json"})
        try:
            return urllib.request.urlopen(req).status
        except urllib.error.HTTPError as e:
            return e.code

    try:
        assert post("/api/devices/add", {"rx_id": 1, "name": "", "room": "거실"}) == 400
        assert post("/api/devices/add", {"rx_id": 1, "name": "A", "room": "거실"}) == 200
        snap = json.loads(urllib.request.urlopen(base + "/api/state").read())
        assert snap["devices"][0]["status"] == "online" and snap["presence"]["state"] == "waiting"
        assert snap["engine"]["fall"]["loaded"] is False and "ingest" in snap
        assert post("/api/devices/calibrate", {"rx_id": None}) == 400  # 1 of the 3 receivers
        assert post("/api/devices/remove", {"rx_id": 1}) == 200
        assert post("/api/devices/remove", {"rx_id": 1}) == 400
        guide = urllib.request.urlopen(base + "/api/guide").read().decode("utf-8")
        assert guide.startswith("# WiFi Care 설치 가이드")  # docs/SETUP.md, shown on the 설치 가이드 screen
    finally:
        httpd.shutdown()
