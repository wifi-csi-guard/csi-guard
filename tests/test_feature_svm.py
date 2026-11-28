"""SVM end to end on a synthetic all-in-one session written in the dashboard's file format."""
import json
import pickle

import numpy as np

from pi.collect.session import write_labels, write_packet
from pi.models.feature import svm
from protocol.codec import CsiFlags, CsiPacket, encode

N_SUB, RATE = 32, 100
ROUND = [("empty", 10), ("moving", 10), ("still", 10),
         ("moving", 3), ("fall", 3), ("still", 4), ("moving", 3), ("fall", 3), ("still", 4)]


def amplitude(label, t, k, prev, rng):
    """Toy CSI amplitude: a person shifts the static profile, walking sways it, a fall is a 1 s burst."""
    base = 40 + 8 * np.sin(k * 0.4)
    if label == "empty":
        a = base
    elif label == "still":
        a = base * (1 + 0.15 * np.cos(k * (1.3 if prev == "fall" else 0.7)))  # lying vs sitting
    elif label == "moving":
        a = base * (1 + 0.15 * np.cos(k * 0.7)) * (1 + 0.12 * np.sin(2 * np.pi * 1.5 * t + k))
    else:  # fall: fast swing, then lying
        swing = 0.35 * np.sin(2 * np.pi * 5 * t + k) if t % 3 < 1 else 0
        a = base * (1 + 0.15 * np.cos(k * 1.3)) * (1 + swing)
    return a + rng.normal(0, 0.8, N_SUB)


def write_session(path, rounds=3, receivers=(1, 2)):
    rng = np.random.default_rng(0)
    path.mkdir()
    k = np.arange(N_SUB)
    segs, t = [], 0.0
    for _ in range(rounds):
        for lab, dur in ROUND:
            segs.append((t, t + dur, lab))
            t += dur
    with open(path / "packets.bin", "wb") as f:
        for i in range(int(t * RATE)):
            ts = i / RATE + rng.uniform(0, 0.004)
            j = next(n for n, s in enumerate(segs) if s[0] <= ts < s[1])
            prev = segs[j - 1][2] if j else None
            for rx in receivers:
                amp = amplitude(segs[j][2], ts - segs[j][0], k + rx, prev, rng)
                z = amp * np.exp(1j * rng.uniform(0, 2 * np.pi))  # ESP phase is random per packet
                pairs = np.clip(np.round(np.stack([z.imag, z.real], 1)), -127, 127).astype(int).ravel()
                write_packet(f, ts, encode(CsiPacket(rx_id=rx, seq=i % 65536, esp_time_us=int((ts + 7) * 1e6),
                                                     rssi=-40, csi=pairs.tolist(), flags=CsiFlags.VALID)))
    write_labels(path / "labels.csv", segs)
    (path / "meta.json").write_text(json.dumps({"session_id": path.name, "subject": "A"}), encoding="utf-8")


def test_split_rounds_starts_a_round_at_each_empty():
    segs = [(0, 1, "moving"), (1, 2, "empty"), (2, 3, "fall"), (3, 4, "empty"), (4, 5, "empty"), (5, 6, "still")]
    assert [[s[2] for s in r] for r in svm.split_rounds(segs)] == [["moving"], ["empty", "fall"], ["empty", "empty", "still"]]


def test_svm_on_an_all_in_one_session(tmp_path, monkeypatch, capsys):
    write_session(tmp_path / "S101")
    ws = svm.session_rounds([tmp_path / "S101"])
    groups = svm.round_groups(ws)
    assert sorted(set(groups)) == ["S101/r1", "S101/r2", "S101/r3"]
    assert svm.features(ws.x[:3]).shape == (3, len(svm.FEATURE_NAMES))

    save = tmp_path / "svm.pkl"
    monkeypatch.setattr("sys.argv", ["svm", str(tmp_path / "S101"), "--save", str(save)])
    svm.main()
    out = capsys.readouterr().out
    acc = float(out.split("accuracy")[1].split("%")[0].split()[-1])  # first fold line
    assert "leave one round out" in out and acc >= 80, out

    model = pickle.loads(save.read_bytes())
    pred = model.predict(ws.x)
    assert (pred == ws.y).mean() > 0.9 and (pred[ws.y == "fall"] == "fall").mean() > 0.6

    # the live detector loads it like the CNN and averages predict_proba over receivers
    from pi.detector.live import load_model
    live = load_model(save)
    p = live.predict_proba(ws.x[:5])
    assert p.shape == (5, len(live.classes)) and np.allclose(p.sum(axis=1), 1)
    assert set(live.classes) == {"empty", "moving", "still", "fall"}
