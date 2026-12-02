"""UDP receiver for ESP messages.

`IngestCore` holds all the logic and takes the clock as an argument, so it can
be tested without sockets. `serve()` wraps it in a UDP loop.

Timing: `CsiFrame.t` is the ESP clock (per receiver). Receivers are not time
synced yet (see protocol/SPEC.md), so the Pi receive time is also kept in
`frame.meta["host_t"]` and `snapshot()` lines receivers up by that.

Run: python -m pi.ingest.server [--port 5005] [--no-hello]

Receivers find this server through the HELLO broadcast (pi/ingest/hello.py).
"""
from __future__ import annotations

import argparse
import socket
import time
from collections import deque
from dataclasses import dataclass, field
from typing import Callable

from pi.common.frame import CsiFrame, CsiRecording
from pi.common.timeutil import WrapUnwrapper
from pi.config import DEFAULT_INGEST, IngestConfig
from pi.ingest.esp import EspFrameBuilder
from pi.ingest.hello import HelloBroadcaster
from protocol.codec import CsiPacket, DecodeError, Heartbeat, Hello, decode


@dataclass
class ReceiverStatus:
    rx_id: int
    connected: bool = True
    last_seen: float = 0.0  # host time of the last message
    csi_count: int = 0
    invalid_count: int = 0  # packets the ESP marked invalid, and beamformed ones (pi.ingest.esp)
    lost_count: int = 0  # gaps in seq
    last_heartbeat: Heartbeat | None = None
    addr: str | None = None  # "ip:port" it sends from, when known
    frames: deque = field(default_factory=deque)  # recent CsiFrame, oldest first
    _seq: WrapUnwrapper = field(default_factory=WrapUnwrapper)
    _last_seq: int | None = None


class IngestCore:
    def __init__(
        self,
        cfg: IngestConfig = DEFAULT_INGEST,
        on_frame: Callable[[CsiFrame], None] | None = None,
        on_status: Callable[[int, bool], None] | None = None,
    ):
        self.cfg = cfg
        self.on_frame = on_frame
        self.on_status = on_status
        self.receivers: dict[int, ReceiverStatus] = {}
        self.decode_errors = 0
        self.hellos_seen = 0
        self._build = EspFrameBuilder()

    def handle(self, data: bytes, now: float, addr: tuple | None = None) -> None:
        try:
            msg = decode(data)
        except DecodeError:
            self.decode_errors += 1
            return
        if isinstance(msg, Hello):  # another Pi's broadcast, not from a receiver
            self.hellos_seen += 1
            return

        st = self.receivers.get(msg.rx_id)
        if st is None:
            st = self.receivers[msg.rx_id] = ReceiverStatus(rx_id=msg.rx_id)
            self._emit_status(msg.rx_id, True)
        elif not st.connected:
            st.connected = True
            self._emit_status(msg.rx_id, True)
        st.last_seen = now
        if addr:
            st.addr = f"{addr[0]}:{addr[1]}"
        self._track_seq(st, msg.seq)

        if isinstance(msg, Heartbeat):
            st.last_heartbeat = msg
            return
        if isinstance(msg, CsiPacket):
            frame = self._build(msg)
            if frame is None:
                st.invalid_count += 1
                return
            frame.meta["host_t"] = now
            st.csi_count += 1
            st.frames.append(frame)
            while st.frames and now - st.frames[0].meta["host_t"] > self.cfg.buffer_s:
                st.frames.popleft()
            if self.on_frame:
                self.on_frame(frame)

    def check(self, now: float) -> None:
        """Marks receivers silent for longer than the timeout as disconnected."""
        for st in self.receivers.values():
            if st.connected and now - st.last_seen > self.cfg.disconnect_timeout_s:
                st.connected = False
                self._emit_status(st.rx_id, False)

    def snapshot(self, seconds: float, now: float) -> dict[int, CsiRecording]:
        """Last `seconds` of frames per receiver, selected by Pi receive time."""
        out = {}
        for rx_id, st in self.receivers.items():
            frames = [f for f in st.frames if now - f.meta["host_t"] <= seconds]
            if frames:
                out[rx_id] = CsiRecording.from_frames(frames, meta={"rx_id": rx_id})
        return out

    def _track_seq(self, st: ReceiverStatus, seq: int) -> None:
        s = st._seq(seq)
        if st._last_seq is not None and s > st._last_seq + 1:
            st.lost_count += s - st._last_seq - 1
        if st._last_seq is None or s > st._last_seq:
            st._last_seq = s

    def _emit_status(self, rx_id: int, connected: bool) -> None:
        if self.on_status:
            self.on_status(rx_id, connected)


def serve(cfg: IngestConfig = DEFAULT_INGEST, host: str = "0.0.0.0", report_every: float = 1.0) -> None:
    def on_status(rx_id: int, connected: bool) -> None:
        print(f"[rx{rx_id}] {'connected' if connected else 'DISCONNECTED'}", flush=True)

    core = IngestCore(cfg, on_status=on_status)
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.bind((host, cfg.port))
    sock.settimeout(0.2)
    print(f"listening on udp://{host}:{cfg.port}", flush=True)
    hello = None
    if cfg.hello_interval_s > 0:
        hello = HelloBroadcaster(cfg.hello_interval_s)
        hello.start()
        print(f"HELLO every {cfg.hello_interval_s:g}s to 255.255.255.255:5006", flush=True)

    last_report = time.monotonic()
    prev = {}
    try:
        while True:
            try:
                data, _ = sock.recvfrom(2048)
                core.handle(data, time.monotonic())
            except socket.timeout:
                pass
            now = time.monotonic()
            core.check(now)
            if now - last_report >= report_every:
                parts = []
                for rx_id, st in sorted(core.receivers.items()):
                    rate = (st.csi_count - prev.get(rx_id, 0)) / (now - last_report)
                    prev[rx_id] = st.csi_count
                    state = "ok" if st.connected else "DOWN"
                    parts.append(f"rx{rx_id} {state} {rate:5.1f}/s lost={st.lost_count} invalid={st.invalid_count}")
                if not parts and hello is not None and hello.last_sent == 0:
                    parts.append("no receivers yet (HELLO not sent: no network adapter)")
                print(" | ".join(parts) or "no receivers yet", flush=True)
                last_report = now
    except KeyboardInterrupt:
        pass
    finally:
        if hello is not None:
            hello.stop()
        sock.close()


def main() -> None:
    ap = argparse.ArgumentParser(description="Receive ESP CSI messages over UDP")
    ap.add_argument("--port", type=int, default=DEFAULT_INGEST.port)
    ap.add_argument("--timeout", type=float, default=DEFAULT_INGEST.disconnect_timeout_s, help="disconnect timeout (s)")
    ap.add_argument("--no-hello", action="store_true", help="do not broadcast HELLO (receivers need a fixed IP)")
    args = ap.parse_args()
    serve(IngestConfig(port=args.port, disconnect_timeout_s=args.timeout,
                       hello_interval_s=0 if args.no_hello else DEFAULT_INGEST.hello_interval_s))


if __name__ == "__main__":
    main()
