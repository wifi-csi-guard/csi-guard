import numpy as np
import pytest

from pi.common.frame import CsiRecording
from pi.config import DEFAULT_RESAMPLE, IngestConfig, WindowConfig
from pi.detector.live import LiveDetector, StateConfirmer, format_decision, last_window
from pi.ingest.server import IngestCore
from protocol.codec import CsiFlags, CsiPacket, encode


def test_confirmer_needs_repeats_except_fall():
    c = StateConfirmer(confirm=2, confirm_fall=1)
    assert [c.update(x) for x in ["moving", "moving", "still", "moving", "fall"]] == [False, True, False, False, True]
    assert c.state == "fall"
    assert c.update(None) is False and c.state == "fall"  # no data keeps the state
    c.reset()
    assert c.state is None


def test_fall_needs_two_of_the_last_three_decisions():
    c = StateConfirmer(confirm=2, confirm_fall=2, fall_window=3)
    assert [c.update(x) for x in ["still", "fall", "still", "fall"]] == [False, False, False, True]
    c = StateConfirmer(confirm=2, confirm_fall=2, fall_window=3)
    for x in ["fall", "still", "still", "fall", None, "still", "fall"]:  # never 2 falls within 3
        c.update(x)
        assert c.state != "fall"


def test_last_window_handles_duplicates_and_warmup():
    cfg = WindowConfig(length_s=1.0)
    t = np.arange(150) / 100
    t[80] = t[79]  # repeated timestamp
    rec = CsiRecording(1, t, np.ones((150, 4), np.complex64), np.zeros(150, np.float32))
    w = last_window(rec, DEFAULT_RESAMPLE, cfg)
    assert isinstance(w, np.ndarray) and w.shape == (100, 4)
    short = CsiRecording(1, t[:50], np.ones((50, 4), np.complex64), np.zeros(50, np.float32))
    assert last_window(short, DEFAULT_RESAMPLE, cfg) == "warming up"


def test_last_window_after_receiver_restart_and_reorder():
    cfg = WindowConfig(length_s=1.0)
    old, new = 500 + np.arange(150) / 100, np.arange(150) / 100  # ESP clock restarts at 0 after a reflash
    new[[10, 11]] = new[[11, 10]]  # one reordered pair, no duplicates
    t = np.concatenate([old, new])
    csi = np.concatenate([np.full((150, 4), 9), np.ones((150, 4))]).astype(np.complex64)
    w = last_window(CsiRecording(1, t, csi, np.zeros(300, np.float32)), DEFAULT_RESAMPLE, cfg)
    assert isinstance(w, np.ndarray) and np.allclose(w, 1)  # only frames after the restart


class StubModel:
    """Says 'fall' when mean amplitude is above 10, else 'still'."""
    classes = np.array(["fall", "still"])

    def predict_proba(self, x):
        hi = np.abs(x).mean(axis=(1, 2)) > 10
        return np.stack([np.where(hi, 0.9, 0.1), np.where(hi, 0.1, 0.9)], axis=1)


def _feed(core, rx, amp, t0_s, n, rate=100):
    for i in range(n):
        t = t0_s + i / rate
        pkt = CsiPacket(rx_id=rx, seq=int(t * rate), esp_time_us=int(t * 1e6), rssi=-30,
                        csi=[0, amp] * 4, flags=CsiFlags.VALID)  # [imag, real]
        core.handle(encode(pkt), now=t)


def test_live_detector_combines_receivers_and_clears_state():
    core = IngestCore(IngestConfig(disconnect_timeout_s=1.0))
    det = LiveDetector(StubModel(), core, window_cfg=WindowConfig(length_s=1.0))
    _feed(core, 1, 20, 0.0, 150)
    _feed(core, 2, 20, 0.0, 150)
    d = det.decide(now=1.5)
    assert d.raw == "fall" and d.state is None and set(d.per_rx) == {1, 2}  # 1 of the needed 2 falls in 3
    d = det.decide(now=1.5)
    assert d.state == "fall" and d.changed
    assert "FALL" in format_decision(d, 0.0)

    _feed(core, 1, 2, 1.5, 150)  # rx1 goes quiet-looking, rx2 stops sending
    core.check(3.0)
    d = det.decide(now=3.0)
    assert set(d.per_rx) == {1} and d.raw == "still" and d.state == "fall"  # needs 2 in a row
    assert det.decide(now=3.0).state == "still"

    core.check(10.0)  # everyone disconnected
    d = det.decide(now=10.0)
    assert d.state is None and d.changed


def test_cnn_save_load_roundtrip(tmp_path):
    pytest.importorskip("torch")
    from pi.models.deep.cnn import CnnClassifier, CnnConfig
    rng = np.random.default_rng(0)
    x = (20 + rng.normal(0, 1, (16, 40, 6))).astype(np.complex64)
    y = np.array(["a", "b"] * 8)
    m = CnnClassifier(CnnConfig(epochs=2, batch_size=8, channels=(4,), time_pool=2)).fit(x, y)
    m.save(tmp_path / "m.pt")
    back = CnnClassifier.load(tmp_path / "m.pt")
    np.testing.assert_allclose(back.predict_proba(x), m.predict_proba(x), atol=1e-6)
    assert list(back.classes) == ["a", "b"]


def test_fall_or_everyday_mode_needs_no_window_model():
    class Events:  # stands in for LiveFallEvents: one fall decided on the third call
        HISTORY_S = 20.0
        calls = 0

        def check(self, frames, now):
            self.calls += 1
            assert set(frames) == {1, 2}
            return (0.2, 0.9, 0.95) if self.calls == 3 else None

    core = IngestCore(IngestConfig())
    _feed(core, 1, 20, 0.0, 150)
    _feed(core, 2, 20, 0.0, 150)
    det = LiveDetector(None, core, window_cfg=WindowConfig(length_s=1.0), fall_events=Events())
    assert [det.decide(now=1.5).state for _ in range(2)] == [None, "daily"]  # everyday life, confirmed twice
    d = det.decide(now=1.5)
    assert d.raw == "fall" and d.state == "fall" and d.changed and d.probs["fall_event"] == 0.95


def test_recent_frames_use_device_times_on_the_host_clock():
    """Host receive times jitter (UDP bursts); the 10 ms fall features need the ESP's evenly spaced times."""
    from collections import deque
    from types import SimpleNamespace

    from pi.common.frame import CsiFrame
    from pi.detector.live import _frames_since

    rng = np.random.default_rng(0)
    dev = 1000.0 + np.arange(200) * 0.01  # ESP clock, 100 Hz
    host = dev - 990.0 + rng.uniform(0, 0.05, 200)  # host clock 990 s behind, receive jitter up to 50 ms
    st = SimpleNamespace(frames=deque(CsiFrame(1, d, np.ones(4, np.complex64), -50.0, meta={"host_t": h})
                                      for d, h in zip(dev, host)))
    t, csi = _frames_since(st, now=host[-1], seconds=60)
    assert len(t) == 200 and csi.shape == (200, 4)
    assert np.allclose(np.diff(t), 0.01)  # evenly spaced, not the jittered receive times
    assert abs(np.median(t - host)) < 0.03  # but on the host clock (labels, alerts)
