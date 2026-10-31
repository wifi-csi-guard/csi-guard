import socket
import time

import numpy as np
import pytest

from pi.common.frame import CsiRecording, iq_to_complex
from pi.config import IngestConfig
from pi.ingest.server import IngestCore
from pi.sim import fake_esp
from protocol.codec import CsiFlags, CsiPacket, Heartbeat, decode, encode


def csi_pkt(rx=1, seq=0, t_us=0, flags=CsiFlags.VALID):
    return encode(CsiPacket(rx_id=rx, seq=seq, esp_time_us=t_us, rssi=-30, csi=[1, 2, 3, 4], flags=flags))


def hb_pkt(rx=1, seq=0):
    return encode(Heartbeat(rx_id=rx, seq=seq, esp_time_us=0, uptime_s=1, csi_count=0, drop_count=0, ap_rssi=-40))


def test_core_collects_frames_and_counts_problems():
    frames, events = [], []
    core = IngestCore(IngestConfig(), on_frame=frames.append, on_status=lambda rx, ok: events.append((rx, ok)))
    core.handle(csi_pkt(seq=0, t_us=0), now=0.0)
    core.handle(hb_pkt(seq=1), now=0.01)
    core.handle(csi_pkt(seq=4, t_us=30_000), now=0.03)  # seq 2, 3 lost
    core.handle(csi_pkt(seq=5, flags=CsiFlags.NONE), now=0.04)  # ESP marked invalid
    core.handle(b"garbage", now=0.05)
    st = core.receivers[1]
    assert (st.csi_count, st.lost_count, st.invalid_count, core.decode_errors) == (2, 2, 1, 1)
    assert st.last_heartbeat is not None and events == [(1, True)]
    assert frames[1].t - frames[0].t == pytest.approx(0.03)
    assert frames[0].meta["host_t"] == 0.0


def test_core_disconnect_and_reconnect():
    events = []
    core = IngestCore(IngestConfig(disconnect_timeout_s=10), on_status=lambda rx, ok: events.append((rx, ok)))
    core.handle(hb_pkt(rx=2, seq=0), now=0.0)
    core.check(now=9.9)
    assert core.receivers[2].connected
    core.check(now=10.1)
    assert not core.receivers[2].connected
    core.handle(hb_pkt(rx=2, seq=1), now=12.0)
    assert events == [(2, True), (2, False), (2, True)]


def test_core_buffer_and_snapshot_per_receiver():
    core = IngestCore(IngestConfig(buffer_s=1.0))
    for i in range(30):  # 0.125 s steps are exact in binary, so no boundary rounding
        for rx in (1, 2):
            core.handle(csi_pkt(rx=rx, seq=i, t_us=i * 125_000), now=i * 0.125)
    assert len(core.receivers[1].frames) == 9  # only the last 1 s is kept
    snap = core.snapshot(0.5, now=29 * 0.125)
    assert set(snap) == {1, 2} and len(snap[1]) == 5 and snap[2].n_sub == 2


def test_complex_to_iq_round_trips():
    raw = [-9, -20, 5, 21, 127, -128]
    assert fake_esp.complex_to_iq(iq_to_complex(raw)) == raw


def test_packets_from_recording_keeps_timing_and_wraps():
    rec = CsiRecording(rx_id=1, t=np.array([0.0, 0.01, 0.02]), csi=np.ones((3, 2), np.complex64),
                       rssi=np.full(3, -30, np.float32))
    pkts = fake_esp.packets_from_recording(rec, rx_id=3, start_us=2**32 - 10_000, seq0=0)
    assert [p.esp_time_us for p in pkts] == [2**32 - 10_000, 0, 10_000]
    assert all(p.rx_id == 3 and p.n_sub == 2 for p in pkts)


def _free_udp_port():
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


def test_fake_esp_to_core_over_udp():
    rng = np.random.default_rng(0)
    n = 40
    rec = CsiRecording(rx_id=1, t=np.arange(n) * 0.01,
                       csi=(rng.integers(-20, 20, (n, 4)) + 1j * rng.integers(-20, 20, (n, 4))).astype(np.complex64),
                       rssi=np.full(n, -30, np.float32))
    port = _free_udp_port()
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.bind(("127.0.0.1", port))
    sock.settimeout(0.2)
    core = IngestCore(IngestConfig(port=port))

    threads, truth = fake_esp.run([fake_esp.Clip(rec, "moving")] * 2, [1, 2, 3], ("127.0.0.1", port), speed=4.0)
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline and (any(t.is_alive() for t in threads) or True):
        try:
            data, _ = sock.recvfrom(2048)
            core.handle(data, time.monotonic())
        except socket.timeout:
            if not any(t.is_alive() for t in threads):
                break
    sock.close()

    assert set(core.receivers) == {1, 2, 3}
    for st in core.receivers.values():
        assert st.csi_count == 2 * n and st.lost_count == 0
        np.testing.assert_allclose(st.frames[0].csi, rec.csi[0])
    assert [row[3] for row in truth] == ["moving", "moving"]


def test_fake_esp_stop_rx_goes_silent():
    rec = CsiRecording(rx_id=1, t=np.arange(200) * 0.01, csi=np.ones((200, 2), np.complex64),
                       rssi=np.full(200, -30, np.float32))
    port = _free_udp_port()
    threads, _ = fake_esp.run([fake_esp.Clip(rec)], [1, 2], ("127.0.0.1", port), speed=4.0,
                              stop_rx=2, stop_after=0.1)
    for t in threads:
        t.join(5)
    sent = {t.rx_id: t.sent for t in threads}
    assert sent[1] == 200 and sent[2] < 200


def test_core_ignores_hello():
    from protocol.codec import Hello
    core = IngestCore(IngestConfig())
    core.handle(encode(Hello(seq=7)), now=0.0)
    assert core.receivers == {} and core.hellos_seen == 1 and core.decode_errors == 0


def test_hello_broadcaster_sends_every_interval():
    from pi.ingest.hello import HelloBroadcaster
    from protocol.codec import Hello
    port = _free_udp_port()
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.bind(("127.0.0.1", port))
    sock.settimeout(2)
    hb = HelloBroadcaster(interval_s=0.05, addr="127.0.0.1", port=port, sources=["127.0.0.1"])
    hb.start()
    try:
        msgs = [decode(sock.recvfrom(64)[0]) for _ in range(3)]
    finally:
        hb.stop()
        sock.close()
    assert all(isinstance(m, Hello) for m in msgs)
    assert [m.seq for m in msgs] == [0, 1, 2] and hb.last_sent == 1
