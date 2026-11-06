import json
import socket
import threading
import time

import numpy as np
import pytest

from pi.collect import record
from pi.collect.session import dataset_items, load_session, read_packets, summary, write_packet
from pi.config import IngestConfig, WindowConfig
from pi.eval.dataset import build
from protocol.codec import CsiFlags, CsiPacket, Heartbeat, encode


def pkt(rx, i, esp_t0_us=5_000_000, amp=10):
    return encode(CsiPacket(rx_id=rx, seq=i, esp_time_us=esp_t0_us + i * 10_000, rssi=-35,
                            csi=[0, amp] * 6, flags=CsiFlags.VALID))


def test_parse_plan():
    steps = record.parse_plan("empty:30, fall:5,none:2")
    assert [(s.label, s.seconds) for s in steps] == [("empty", 30), ("fall", 5), (None, 2)]
    with pytest.raises(ValueError):
        record.parse_plan("walk:10")


def test_packets_file_roundtrip_and_truncation(tmp_path):
    p = tmp_path / "packets.bin"
    with open(p, "wb") as f:
        write_packet(f, 0.5, b"abc")
        write_packet(f, 1.25, b"")
        f.write(b"\x00\x01")  # cut-off record
    assert list(read_packets(p)) == [(0.5, b"abc"), (1.25, b"")]


def test_recorder_keys_labels_and_load(tmp_path):
    said = []
    rec = record.Recorder(tmp_path / "S001", {"session_id": "S001", "date": "2026-11-03", "subject": "A",
                                             "layout": "L1", "band": "5g", "note": ""}, say=said.append)
    t0 = 1000.0
    rec.start(t0)
    # host clock = t0 + i/100, ESP clock starts at 5 s -> offset 5 - 1000
    for i in range(600):
        now = t0 + i / 100
        if i == 100:
            rec.key("2", now)  # moving from 1 s
        if i == 300:
            rec.key("4", now)  # fall from 3 s
        if i == 350:
            rec.key("0", now)  # transition from 3.5 s
        if i == 400:
            rec.key("3", now)  # still from 4 s
        rec.handle(pkt(1, i), now)
        rec.handle(pkt(2, i, esp_t0_us=9_000_000, amp=20), now + 0.002)
        if i % 100 == 0:
            rec.handle(encode(Heartbeat(rx_id=1, seq=10_000 + i, esp_time_us=0, uptime_s=1, csi_count=i,
                                        drop_count=0, ap_rssi=-40)), now)
        rec.tick(now)
    rec.key("q", t0 + 6.0)
    assert rec.stopped
    csv_path = tmp_path / "sessions.csv"
    meta = rec.finish(t0 + 6.0, csv_path)
    assert meta["receivers"] == [1, 2] and meta["labels"] == ["fall", "moving", "still"]
    assert csv_path.read_text(encoding="utf-8").splitlines()[1].startswith("S001,2026-11-03,L1,5g,fall+moving+still,A")
    assert any("라벨 → 낙상" in s for s in said)

    s = load_session(tmp_path / "S001")
    assert s.labels == [(1.0, 3.0, "moving"), (3.0, 3.5, "fall"), (4.0, 6.0, "still")]
    assert set(s.recordings) == {1, 2} and len(s.recordings[1]) == 600
    assert s.offsets[1] == pytest.approx(5.0, abs=0.01) and s.offsets[2] == pytest.approx(9.0 - 0.002, abs=0.01)
    assert s.labels_for(2)[0][0] == pytest.approx(10.0, abs=0.01)  # 1 s host -> 10 s on rx2's clock
    assert "rx1: 600 frames" in summary(s)
    assert json.loads((tmp_path / "S001" / "meta.json").read_text(encoding="utf-8"))["subject"] == "A"

    ws = build(dataset_items([s]), window_cfg=WindowConfig(length_s=1.0, overlap=0.5))
    assert set(ws.y) == {"moving", "fall", "still"} and set(ws.person) == {"A"}  # 0.5 s fall = half a 1 s window


def test_recorder_plan_drives_labels(tmp_path):
    said = []
    rec = record.Recorder(tmp_path / "S002", {"session_id": "S002", "date": "d", "subject": "B"},
                          plan=record.parse_plan("empty:2,fall:1,still:2"), say=said.append)
    rec.start(0.0)
    for i in range(600):
        rec.tick(i / 100)
    meta = rec.finish(6.0)
    assert [(round(a, 2), round(b, 2), lab) for a, b, lab in rec.labels.segments] == \
        [(0.0, 2.0, "empty"), (2.0, 3.0, "fall"), (3.0, 5.0, "still")]
    assert sum("다음: 낙상" in s for s in said) == 2  # countdown 2, 1 once each (step is 2 s long)
    assert meta["labels"] == ["empty", "fall", "still"]


def test_recorder_refuses_existing_session(tmp_path):
    (tmp_path / "S003").mkdir()
    with pytest.raises(FileExistsError):
        record.Recorder(tmp_path / "S003", {})


def test_run_over_udp(tmp_path):
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    rec = record.Recorder(tmp_path / "S004", {"session_id": "S004", "date": "d", "subject": "C"},
                          plan=record.parse_plan("moving:5"), say=lambda m: None)

    def send():
        time.sleep(0.2)
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as out:
            for i in range(50):
                out.sendto(pkt(3, i), ("127.0.0.1", port))
                time.sleep(0.005)

    th = threading.Thread(target=send)
    th.start()
    meta = record.run(rec, IngestConfig(port=port, hello_interval_s=0), duration_s=1.0)
    th.join()
    assert meta["receivers"] == [3] and meta["packets"] == 50
    assert len(load_session(tmp_path / "S004").recordings[3]) == 50


def test_recorder_beep_cues(tmp_path):
    cues = []
    rec = record.Recorder(tmp_path / "S005", {"session_id": "S005", "date": "d", "subject": "D"},
                          plan=record.parse_plan("none:4,moving:4"), say=lambda m: None, cue=cues.append)
    rec.start(0.0)
    for i in range(900):
        rec.tick(i / 100)
    rec.finish(9.0)
    assert cues == ["step:none", "tick", "tick", "tick", "step:moving", "end"]
    beeps = [hz for hz, _ in record.cue_tones("step:moving") if hz]
    assert len(beeps) == 2  # moving = key 2
    assert len([hz for hz, _ in record.cue_tones("step:still") if hz]) == 3
    assert record.cue_tones("step:none") == record.PAUSE_TONE
