"""Fake ESP: replays recordings over UDP in the v1 message format.

Lets the Pi side run end to end without hardware. Every receiver replays the
same clips at the recorded timing (WiFall has only one receiver per clip),
sends a HEARTBEAT every second, and can be made to go silent to test
disconnect detection. The true label timeline can be written to a CSV.

Run: python -m pi.sim.fake_esp --wifall data/raw/wifall/WiFall --rx 1 2 3
"""
from __future__ import annotations

import argparse
import csv
import random
import socket
import threading
import time
from dataclasses import dataclass
from typing import Iterable, Iterator

import numpy as np

from pi.common.frame import CsiRecording
from pi.config import DEFAULT_INGEST
from protocol.codec import CsiFlags, CsiPacket, Heartbeat, LtfType, RateMode, encode


def complex_to_iq(csi: np.ndarray) -> list[int]:
    """complex row -> ESP raw [imag, real] i8 values. NaN becomes 0."""
    c = np.nan_to_num(csi)
    out = np.empty(c.size * 2, dtype=np.int64)
    out[0::2] = np.rint(c.imag)
    out[1::2] = np.rint(c.real)
    return np.clip(out, -128, 127).tolist()


@dataclass
class Clip:
    recording: CsiRecording
    label: str = ""


def packets_from_recording(rec: CsiRecording, rx_id: int, start_us: int, seq0: int, channel: int = 0) -> list[CsiPacket]:
    """One CSI packet per sample. ESP time is start_us + t (wraps like the real u32 counter)."""
    t0 = rec.t[0]
    return [
        CsiPacket(
            rx_id=rx_id,
            seq=(seq0 + i) & 0xFFFFFFFF,
            esp_time_us=(start_us + int(round((t - t0) * 1e6))) & 0xFFFFFFFF,
            rssi=int(round(float(rssi))),
            csi=complex_to_iq(row),
            rate_mode=RateMode.LOW,
            channel=channel,
            bandwidth_mhz=20,
            ltf_type=LtfType.UNKNOWN,
            flags=CsiFlags.VALID,
        )
        for i, (t, row, rssi) in enumerate(zip(rec.t, rec.csi, rec.rssi))
    ]


class FakeReceiver(threading.Thread):
    def __init__(self, rx_id: int, clips: list[Clip], addr: tuple[str, int], speed: float = 1.0,
                 stop_after: float | None = None, start_us: int = 0, truth: list | None = None,
                 loop: bool = False, gap_s: float = 0.0):
        super().__init__(daemon=True)
        self.rx_id, self.clips, self.addr, self.speed = rx_id, clips, addr, speed
        self.stop_after, self.start_us, self.truth, self.loop, self.gap_s = stop_after, start_us, truth, loop, gap_s
        self.sent = 0
        self.stopped = threading.Event()
        self._seq = 0

    def run(self) -> None:
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        t_start = time.perf_counter()
        esp_us = self.start_us
        next_hb = 0.0
        try:
            for clip in self._clip_stream():
                rec = clip.recording
                pkts = packets_from_recording(rec, self.rx_id, esp_us, 0)
                clip_t0 = time.perf_counter()
                if self.truth is not None:
                    self.truth.append((self.rx_id, round(clip_t0 - t_start, 3), round(clip_t0 - t_start + rec.duration / self.speed, 3), clip.label))
                for pkt, t in zip(pkts, rec.t - rec.t[0]):
                    due = clip_t0 + t / self.speed
                    while True:
                        now = time.perf_counter()
                        if self.stopped.is_set() or (self.stop_after is not None and now - t_start >= self.stop_after):
                            return
                        if now - t_start >= next_hb:
                            sock.sendto(encode(self._heartbeat(esp_us, now - t_start)), self.addr)
                            next_hb += 1.0 / self.speed
                        if now >= due:
                            break
                        time.sleep(min(due - now, 0.002))
                    pkt.seq = self._next_seq()  # heartbeats share the counter, so number at send time
                    sock.sendto(encode(pkt), self.addr)
                    self.sent += 1
                esp_us = (esp_us + int(round((rec.duration + self.gap_s) * 1e6))) & 0xFFFFFFFF
                if self.gap_s:
                    time.sleep(self.gap_s / self.speed)
        finally:
            sock.close()
            self.stopped.set()

    def _clip_stream(self) -> Iterator[Clip]:
        while True:
            yield from self.clips
            if not self.loop:
                return

    def _next_seq(self) -> int:
        s = self._seq
        self._seq = (self._seq + 1) & 0xFFFFFFFF
        return s

    def _heartbeat(self, esp_us: int, elapsed: float) -> Heartbeat:
        return Heartbeat(rx_id=self.rx_id, seq=self._next_seq(), esp_time_us=esp_us & 0xFFFFFFFF,
                         uptime_s=int(elapsed), csi_count=self.sent, drop_count=0, ap_rssi=-40)


def load_wifall_clips(root: str, max_clips: int | None, seed: int | None) -> list[Clip]:
    """Picks clips by file list first so only the chosen ones are parsed."""
    from pathlib import Path
    from pi.ingest import wifall
    files = sorted(Path(root).glob("*/*/*.csv"))
    if seed is not None:
        random.Random(seed).shuffle(files)
    if max_clips:
        files = files[:max_clips]
    return [Clip(wifall.load_file(f), wifall.STATE_MAP[f.parent.name.lower()]) for f in files]


def run(clips: list[Clip], rx_ids: Iterable[int], addr: tuple[str, int], speed: float = 1.0,
        stop_rx: int | None = None, stop_after: float | None = None, loop: bool = False,
        gap_s: float = 0.0, start_us: int = 0) -> tuple[list[FakeReceiver], list]:
    truth: list = []
    threads = [
        FakeReceiver(rx, clips, addr, speed, stop_after if rx == stop_rx else None,
                     start_us, truth if i == 0 else None, loop, gap_s)
        for i, rx in enumerate(rx_ids)
    ]
    for th in threads:
        th.start()
    return threads, truth


def main() -> None:
    ap = argparse.ArgumentParser(description="Replay WiFall clips as fake ESP receivers over UDP")
    ap.add_argument("--wifall", required=True, help="WiFall root folder (holds ID0..ID9)")
    ap.add_argument("--rx", type=int, nargs="+", default=[1, 2, 3], help="receiver ids to simulate")
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=DEFAULT_INGEST.port)
    ap.add_argument("--speed", type=float, default=1.0, help="playback speed factor")
    ap.add_argument("--max-clips", type=int, default=20)
    ap.add_argument("--seed", type=int, default=0, help="shuffle seed; -1 keeps file order")
    ap.add_argument("--gap", type=float, default=0.5, help="pause between clips (s)")
    ap.add_argument("--loop", action="store_true")
    ap.add_argument("--stop-rx", type=int, help="receiver that goes silent")
    ap.add_argument("--stop-after", type=float, help="seconds before --stop-rx goes silent")
    ap.add_argument("--truth", help="write the label timeline to this CSV")
    args = ap.parse_args()

    clips = load_wifall_clips(args.wifall, args.max_clips, None if args.seed < 0 else args.seed)
    print(f"{len(clips)} clips, receivers {args.rx} -> udp://{args.host}:{args.port}", flush=True)
    threads, truth = run(clips, args.rx, (args.host, args.port), args.speed, args.stop_rx,
                         args.stop_after, args.loop, args.gap)
    try:
        for th in threads:
            while th.is_alive():
                th.join(0.5)
    except KeyboardInterrupt:
        for th in threads:
            th.stopped.set()
    print("sent: " + ", ".join(f"rx{th.rx_id}={th.sent}" for th in threads), flush=True)
    if args.truth:
        with open(args.truth, "w", newline="", encoding="utf-8") as f:
            w = csv.writer(f)
            w.writerow(["rx_id", "start_s", "end_s", "label"])
            w.writerows(truth)


if __name__ == "__main__":
    main()
