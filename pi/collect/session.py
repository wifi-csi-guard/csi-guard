"""Collection session files and loading them for training.

A session is one folder:

    data/raw/sessions/<session_id>/
        packets.bin   every UDP datagram as received: [f64 host_s][u16 length][bytes], little-endian
        labels.csv    start_s,end_s,label   (host seconds since the session started)
        meta.json     session_id, date, subject, layout, band, note, receivers, duration_s

Raw datagrams are kept unchanged, so a later protocol or loader fix can be
applied to old sessions. Labels are in Pi time; `load_session` moves them to
each receiver's ESP time using the median offset between the two clocks.
"""
from __future__ import annotations

import csv
import json
import struct
from dataclasses import dataclass, field
from pathlib import Path
from typing import BinaryIO, Iterator

import numpy as np

from pi.common.frame import CsiFrame, CsiRecording
from pi.dsp.window import Segment
from pi.ingest.esp import EspFrameBuilder
from protocol.codec import CsiPacket, DecodeError, decode

_REC = struct.Struct("<dH")


def write_packet(f: BinaryIO, host_s: float, data: bytes) -> None:
    f.write(_REC.pack(host_s, len(data)))
    f.write(data)


def read_packets(path: str | Path) -> Iterator[tuple[float, bytes]]:
    with open(path, "rb") as f:
        while True:
            head = f.read(_REC.size)
            if len(head) < _REC.size:
                return  # a cut-off last record (power loss) is ignored
            host_s, n = _REC.unpack(head)
            data = f.read(n)
            if len(data) < n:
                return
            yield host_s, data


def write_labels(path: str | Path, segments: list[Segment]) -> None:
    with open(path, "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["start_s", "end_s", "label"])
        for s, e, lab in segments:
            w.writerow([f"{s:.3f}", f"{e:.3f}", lab])


def read_labels(path: str | Path) -> list[Segment]:
    with open(path, newline="", encoding="utf-8") as f:
        return [(float(r["start_s"]), float(r["end_s"]), r["label"]) for r in csv.DictReader(f)]


@dataclass
class Session:
    path: Path
    meta: dict
    labels: list[Segment]  # host time
    recordings: dict[int, CsiRecording]  # rx_id -> ESP time
    offsets: dict[int, float]  # rx_id -> ESP time minus host time (s)
    decode_errors: int = 0
    invalid: dict[int, int] = field(default_factory=dict)

    @property
    def person(self) -> str:
        return str(self.meta.get("subject", ""))

    def labels_for(self, rx_id: int) -> list[Segment]:
        off = self.offsets[rx_id]
        return [(s + off, e + off, lab) for s, e, lab in self.labels]


def load_session(path: str | Path) -> Session:
    path = Path(path)
    meta = json.loads((path / "meta.json").read_text(encoding="utf-8")) if (path / "meta.json").exists() else {}
    labels = read_labels(path / "labels.csv") if (path / "labels.csv").exists() else []
    build = EspFrameBuilder()
    frames: dict[int, list[CsiFrame]] = {}
    host: dict[int, list[float]] = {}
    errors, invalid = 0, {}
    for host_s, data in read_packets(path / "packets.bin"):
        try:
            msg = decode(data)
        except DecodeError:
            errors += 1
            continue
        if not isinstance(msg, CsiPacket):
            continue
        f = build(msg)
        if f is None:
            invalid[msg.rx_id] = invalid.get(msg.rx_id, 0) + 1
            continue
        frames.setdefault(f.rx_id, []).append(f)
        host.setdefault(f.rx_id, []).append(host_s)

    recordings, offsets = {}, {}
    for rx_id, fs in frames.items():
        rec = CsiRecording.from_frames(fs, meta={"session": meta.get("session_id", path.name), "rx_id": rx_id})
        order = np.argsort(rec.t, kind="stable")  # UDP may reorder; keep strictly increasing time
        keep = order[np.concatenate([[True], np.diff(rec.t[order]) > 0])]
        h = np.asarray(host[rx_id])[keep]
        recordings[rx_id] = CsiRecording(rx_id, rec.t[keep], rec.csi[keep], rec.rssi[keep], rec.meta)
        offsets[rx_id] = float(np.median(recordings[rx_id].t - h))
    return Session(path, meta, labels, recordings, offsets, errors, invalid)


def dataset_items(sessions: list[Session]):
    """(recording, segments, person, source) per receiver, for pi.eval.dataset.build."""
    for s in sessions:
        for rx_id, rec in sorted(s.recordings.items()):
            yield rec, s.labels_for(rx_id), s.person, f"{s.path.name}/rx{rx_id}"


def summary(s: Session) -> str:
    lines = [f"session {s.meta.get('session_id', s.path.name)}  subject={s.person or '-'}  "
             f"layout={s.meta.get('layout', '-')}  band={s.meta.get('band', '-')}"]
    for rx_id, rec in sorted(s.recordings.items()):
        gaps = np.diff(rec.t)
        lines.append(f"  rx{rx_id}: {len(rec)} frames, {rec.duration:.1f}s, {len(rec) / max(rec.duration, 1e-9):.1f}/s, "
                     f"{rec.n_sub} subcarriers, longest gap {gaps.max() if len(gaps) else 0:.2f}s, "
                     f"invalid {s.invalid.get(rx_id, 0)}")
    total: dict[str, float] = {}
    for a, b, lab in s.labels:
        total[lab] = total.get(lab, 0.0) + (b - a)
    lines.append("  labels: " + (", ".join(f"{k} {v:.0f}s" for k, v in sorted(total.items())) or "none"))
    if s.decode_errors:
        lines.append(f"  undecodable datagrams: {s.decode_errors}")
    return "\n".join(lines)


def main() -> None:
    import argparse
    import sys
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser(description="Summarize recorded sessions")
    ap.add_argument("paths", nargs="+", help="session folders")
    for p in ap.parse_args().paths:
        print(summary(load_session(p)))


if __name__ == "__main__":
    main()
