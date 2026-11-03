"""Record a collection session: raw UDP from the receivers + labels from the keyboard.

Run (Pi or PC on the same router as the receivers):
    python -m pi.collect.record --session S001 --subject A --layout L1 --band 5g

Keys while recording:
    1 empty   2 moving   3 still   4 fall   0 / space  no label (transition)   q  stop and save

With --plan the labels follow a timed script and the console counts down to
each step, so the operator only has to cue the subject; keys still override:
    --plan "empty:30,moving:30,still:30,fall:5,still:10"

--beep adds sound cues for recording alone (out of sight of the screen):
short ticks 3-2-1 before each step, then the step's number of beeps
(empty 1, moving 2, still 3, fall 4 = the keys), one low tone for a pause
('none') and three falling tones when the plan ends.

Files go to data/raw/sessions/<session>/ (see pi/collect/session.py) and one
row is appended to data/sessions.csv.
"""
from __future__ import annotations

import argparse
import csv
import datetime as dt
import json
import math
import queue
import socket
import sys
import threading
import time
from dataclasses import dataclass
from pathlib import Path

from pi.collect.keys import KeyReader
from pi.collect.session import write_labels, write_packet
from pi.config import DEFAULT_INGEST, LABELS, IngestConfig
from pi.dsp.window import Segment
from pi.ingest.hello import HelloBroadcaster
from pi.ingest.server import IngestCore

KEYS = {str(i + 1): lab for i, lab in enumerate(LABELS)} | {"0": None, " ": None}
NAMES = {"empty": "빈 방", "moving": "움직임", "still": "정지", "fall": "낙상", None: "라벨 없음"}


# (frequency Hz, duration ms); frequency 0 = silence
TICK = [(880, 120)]
PAUSE_TONE = [(440, 400)]
END_TONES = [(1047, 250), (0, 80), (784, 250), (0, 80), (523, 500)]


def cue_tones(cue: str) -> list[tuple[int, int]]:
    """'tick' | 'step:<label or none>' | 'end' -> tones. Steps beep their key number."""
    if cue == "tick":
        return TICK
    if cue == "end":
        return END_TONES
    label = cue.removeprefix("step:")
    if label == "none":
        return PAUSE_TONE
    n = LABELS.index(label) + 1
    tones = []
    for i in range(n):
        tones += [(1320, 220)] + ([(0, 150)] if i < n - 1 else [])
    return tones


class Beeper:
    """Plays cues on a background thread so the receive loop never waits on the speaker."""

    def __init__(self):
        self._q: queue.Queue = queue.Queue()
        self._play = self._backend()
        threading.Thread(target=self._loop, daemon=True).start()

    def __call__(self, cue: str) -> None:
        self._q.put(cue)

    def _loop(self) -> None:
        while True:
            for hz, ms in cue_tones(self._q.get()):
                self._play(hz, ms)

    @staticmethod
    def _backend():
        try:
            import winsound  # Windows: tones through the sound card

            return lambda hz, ms: winsound.Beep(hz, ms) if hz else time.sleep(ms / 1000)
        except ImportError:  # Pi / Linux: terminal bell, one per tone
            def bell(hz, ms):
                if hz:
                    sys.stdout.write("")
                    sys.stdout.flush()
                time.sleep(max(ms, 150) / 1000)
            return bell


@dataclass
class PlanStep:
    label: str | None
    seconds: float


def parse_plan(text: str) -> list[PlanStep]:
    """"empty:30,moving:30,none:5" -> steps. 'none' = unlabeled pause."""
    steps = []
    for part in text.split(","):
        name, _, sec = part.strip().partition(":")
        label = None if name.lower() == "none" else name.lower()
        if label is not None and label not in LABELS:
            raise ValueError(f"unknown label in plan: {name} (use {', '.join(LABELS)}, none)")
        steps.append(PlanStep(label, float(sec)))
    return steps


class LabelTimeline:
    def __init__(self):
        self.segments: list[Segment] = []
        self.current: str | None = None
        self._since = 0.0

    def set(self, label: str | None, t: float) -> bool:
        if label == self.current:
            return False
        self.close(t)
        self.current, self._since = label, t
        return True

    def close(self, t: float) -> None:
        if self.current is not None and t > self._since:
            self.segments.append((self._since, t, self.current))
        self._since = t


class Recorder:
    """Session logic without sockets or a real clock, so it can be tested."""

    def __init__(self, out_dir: Path, meta: dict, plan: list[PlanStep] | None = None, say=print, cue=None):
        if out_dir.exists():
            raise FileExistsError(f"{out_dir} already exists; pick another --session")
        out_dir.mkdir(parents=True)
        self.out_dir, self.meta, self.plan, self.say = out_dir, meta, plan or [], say
        self.cue = cue or (lambda name: None)
        self.file = open(out_dir / "packets.bin", "wb")
        self.core = IngestCore(IngestConfig())
        self.labels = LabelTimeline()
        self.t0: float | None = None
        self.packets = 0
        self.stopped = False
        self._step = -1
        self._step_end = 0.0
        self._countdown = None
        self._last_count: dict[int, int] = {}
        self._last_status = 0.0

    def start(self, now: float) -> None:
        self.t0 = now
        self._last_status = 0.0
        if self.plan:
            self._next_step(0.0)

    def rel(self, now: float) -> float:
        return now - self.t0

    def handle(self, data: bytes, now: float) -> None:
        write_packet(self.file, self.rel(now), data)
        self.core.handle(data, now)
        self.packets += 1

    def key(self, ch: str, now: float) -> None:
        if ch.lower() == "q":
            self.stopped = True
        elif ch in KEYS and self.labels.set(KEYS[ch], self.rel(now)):
            self.say(f"[{self.rel(now):6.1f}s] 라벨 → {NAMES[KEYS[ch]]}")

    def tick(self, now: float) -> None:
        t = self.rel(now)
        if self.plan and self._step < len(self.plan) and t >= self._step_end:
            self._next_step(t)
        if self.plan and 0 <= self._step + 1 < len(self.plan):
            left = math.ceil(self._step_end - t)  # 3, 2, 1 in the last three seconds
            if left <= 3 and left != self._countdown:
                self._countdown = left
                self.say(f"  다음: {NAMES[self.plan[self._step + 1].label]} {left}…")
                self.cue("tick")
        if t - self._last_status >= 1.0:
            self.core.check(now)
            self.say(self.status(now))
            self._last_status = t

    def status(self, now: float) -> str:
        parts = [f"{self.rel(now):6.1f}s  [{NAMES[self.labels.current]}]"]
        for rx_id, st in sorted(self.core.receivers.items()):
            rate = st.csi_count - self._last_count.get(rx_id, 0)
            self._last_count[rx_id] = st.csi_count
            parts.append(f"rx{rx_id} {'ok' if st.connected else 'DOWN'} {rate}/s lost={st.lost_count}")
        if len(parts) == 1:
            parts.append("수신기 없음")
        return " | ".join(parts)

    def finish(self, now: float, sessions_csv: Path | None = None) -> dict:
        t = self.rel(now)
        self.labels.close(t)
        self.file.close()
        write_labels(self.out_dir / "labels.csv", self.labels.segments)
        meta = dict(self.meta, duration_s=round(t, 1), packets=self.packets,
                    receivers=sorted(self.core.receivers), labels=sorted({s[2] for s in self.labels.segments}))
        (self.out_dir / "meta.json").write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
        if sessions_csv is not None:
            new = not sessions_csv.exists()
            with open(sessions_csv, "a", newline="", encoding="utf-8") as f:
                w = csv.writer(f)
                if new:
                    w.writerow(["session_id", "date", "layout", "band", "label", "subject", "note"])
                w.writerow([meta["session_id"], meta["date"], meta.get("layout", ""), meta.get("band", ""),
                            "+".join(meta["labels"]), meta.get("subject", ""), meta.get("note", "")])
        return meta

    def _next_step(self, t: float) -> None:
        self._step += 1
        if self._step >= len(self.plan):
            self.labels.set(None, t)
            self.say(f"[{t:6.1f}s] 계획 끝 — q로 저장")
            self.cue("end")
            return
        self._countdown = None
        step = self.plan[self._step]
        self._step_end = t + step.seconds
        self.labels.set(step.label, t)
        self.say(f"[{t:6.1f}s] ▶ {NAMES[step.label]} {step.seconds:g}초")
        self.cue(f"step:{step.label or 'none'}")


def run(rec: Recorder, cfg: IngestConfig = DEFAULT_INGEST, sessions_csv: Path | None = None,
        duration_s: float | None = None) -> dict:
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 1 << 20)
    sock.bind(("0.0.0.0", cfg.port))
    sock.settimeout(0.02)
    hello = HelloBroadcaster(cfg.hello_interval_s) if cfg.hello_interval_s > 0 else None
    if hello:
        hello.start()
    rec.start(time.monotonic())
    try:
        with KeyReader() as keys:
            while not rec.stopped:
                try:
                    data, _ = sock.recvfrom(2048)
                    rec.handle(data, time.monotonic())
                except socket.timeout:
                    pass
                now = time.monotonic()
                while (ch := keys.get()) is not None:
                    rec.key(ch, now)
                rec.tick(now)
                if duration_s is not None and rec.rel(now) >= duration_s:
                    break
    except KeyboardInterrupt:
        pass
    finally:
        if hello:
            hello.stop()
        sock.close()
    return rec.finish(time.monotonic(), sessions_csv)


def main() -> None:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser(description="Record a labeled CSI session")
    ap.add_argument("--session", required=True, help="session id, e.g. S001 (also the folder name)")
    ap.add_argument("--subject", required=True, help="who performs (person id for person-wise splits)")
    ap.add_argument("--layout", default="", help="receiver placement id")
    ap.add_argument("--band", default="", help="5g / 2.4g")
    ap.add_argument("--note", default="")
    ap.add_argument("--plan", help='timed labels, e.g. "empty:30,moving:30,still:30,fall:5,still:10"')
    ap.add_argument("--root", default="data/raw/sessions")
    ap.add_argument("--sessions-csv", default="data/sessions.csv")
    ap.add_argument("--port", type=int, default=DEFAULT_INGEST.port)
    ap.add_argument("--no-hello", action="store_true")
    ap.add_argument("--duration", type=float, help="stop after this many seconds")
    ap.add_argument("--beep", action="store_true",
                    help="sound cues for each --plan step (3-2-1 ticks, then 1-4 beeps = label key)")
    args = ap.parse_args()
    if args.beep and not args.plan:
        ap.error("--beep needs --plan")

    meta = {"session_id": args.session, "date": dt.date.today().isoformat(), "subject": args.subject,
            "layout": args.layout, "band": args.band, "note": args.note, "plan": args.plan or ""}
    rec = Recorder(Path(args.root) / args.session, meta, parse_plan(args.plan) if args.plan else None,
                   cue=Beeper() if args.beep else None)
    print("키: 1 빈 방 · 2 움직임 · 3 정지 · 4 낙상 · 0/스페이스 라벨 없음 · q 저장 후 종료", flush=True)
    if args.beep:
        print("소리: 삐-삐-삐(3·2·1) 뒤 높은 음 1번 빈 방 · 2번 움직임 · 3번 정지 · 4번 낙상 · "
              "낮은 음 = 대기 · 내려가는 3음 = 계획 끝", flush=True)
    cfg = IngestConfig(port=args.port, hello_interval_s=0 if args.no_hello else DEFAULT_INGEST.hello_interval_s)
    meta = run(rec, cfg, Path(args.sessions_csv) if args.sessions_csv else None, args.duration)
    print(f"saved {rec.out_dir}: {meta['duration_s']}s, {meta['packets']} packets, "
          f"receivers {meta['receivers']}, labels {meta['labels']}", flush=True)


if __name__ == "__main__":
    main()
