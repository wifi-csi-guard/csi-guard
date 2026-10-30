"""Live CSI viewer for the patched esp-csi csi_recv_router example (ESP32-C5).

Reads `CSI_DATA,...` lines from the serial port, keeps the router's HE frames
(rx_format 4, 245 subcarriers) and draws:
  - amplitude heatmap, subcarrier x time (last --seconds)
  - motion index: how much the amplitude moves within the last 0.5 s
  - received frames per second in the title

    python firmware/tools/csi_live.py --port COM4
    python firmware/tools/csi_live.py --port COM4 --save run1.txt   # also keep raw lines
    python firmware/tools/csi_live.py --file run1.txt --png out.png  # offline, no window
    python firmware/tools/csi_live.py --udp 5005                     # wireless, from firmware/rx_collector

Close `idf.py monitor` first; only one program can hold the port.
"""
from __future__ import annotations

import argparse
import collections
import threading
import time

import numpy as np

HE_FORMAT = "4"
HE_LEN = 490  # bytes = 245 subcarriers x [imag, real]


def parse_line(line: str, mac: str | None = None):
    """CSI_DATA line -> (esp_time_us, rssi, amplitude[245]) or None if not a router HE frame.

    C5 columns: type,seq,mac,rssi,rate,noise_floor,fft_gain,agc_gain,channel,
    local_timestamp,sig_len,rx_format,len,first_word,data
    """
    if not line.startswith("CSI_DATA,"):
        return None
    f = line.rstrip().split(",", 14)
    if len(f) < 15 or f[11] != HE_FORMAT or f[12] != str(HE_LEN) or (mac and f[2] != mac):
        return None
    try:
        raw = np.array(f[14].strip('"[]').split(","), dtype=np.int16)
    except ValueError:
        return None  # line cut or merged with another print
    if raw.size != HE_LEN:
        return None
    raw = raw.astype(np.float32)
    amp = np.hypot(raw[1::2], raw[0::2])  # [imag, real] per subcarrier
    if f[13] == "1":
        amp[:2] = np.nan  # first 4 bytes invalid
    return int(f[9]), int(f[3]), amp


class Buffer:
    """Thread-safe ring of recent frames plus arrival times for the rate."""

    def __init__(self, n: int):
        self.lock = threading.Lock()
        self.t = collections.deque(maxlen=n)
        self.amp = collections.deque(maxlen=n)
        self.arrivals = collections.deque(maxlen=5000)
        self.rssi = 0
        self.wraps = 0

    def add(self, t_us: int, rssi: int, amp: np.ndarray):
        with self.lock:
            t = (t_us + self.wraps * 2**32) / 1e6
            if self.t and t < self.t[-1] - 2**31 / 1e6:  # u32 µs counter wrapped (~71.6 min)
                self.wraps += 1
                t += 2**32 / 1e6
            elif self.t and (t < self.t[-1] - 1.0 or amp.shape != self.amp[-1].shape):
                # board rebooted, or now sends another format (other router): start over
                self.t.clear()
                self.amp.clear()
                self.wraps = 0
                t = t_us / 1e6
            self.t.append(t)
            self.amp.append(amp)
            self.arrivals.append(time.monotonic())
            self.rssi = rssi

    def snapshot(self):
        with self.lock:
            if not self.amp:
                return None, None, 0.0, 0
            now = time.monotonic()
            rate = sum(1 for a in self.arrivals if now - a <= 1.0)
            return np.array(self.t), np.stack(self.amp), float(rate), self.rssi


def read_serial(port: str, baud: int, buf: Buffer, mac: str | None, save_path: str | None, stop: threading.Event):
    import serial

    out = open(save_path, "a", encoding="utf-8") if save_path else None
    s = serial.Serial(baudrate=baud, timeout=0.5)
    s.dtr = s.rts = False  # opening with DTR/RTS toggling resets the C5; keep it running
    s.port = port
    s.open()
    pending = b""
    with s:
        while not stop.is_set():
            # readline() reads byte by byte and falls behind ~230 KB/s of CSI text
            pending += s.read(max(1, s.in_waiting))
            *lines, pending = pending.split(b"\n")
            for raw in lines:
                line = raw.decode("utf-8", "replace")
                if out and line.startswith("CSI_DATA,"):
                    out.write(line + "\n")
                r = parse_line(line, mac)
                if r:
                    buf.add(*r)
    if out:
        out.close()


def _protocol():
    import sys
    from pathlib import Path

    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))  # repo root, for protocol/
    from protocol import codec
    return codec


def send_hello(addr: str, stop: threading.Event):
    """Broadcast HELLO every second so receivers find this PC without an IP setting (SPEC v1.2)."""
    import socket

    codec = _protocol()
    seq = 0
    while not stop.is_set():
        # Windows sends 255.255.255.255 out of one adapter only (often a WSL/VPN one), so send
        # once from every local IPv4; re-read each time in case DHCP changed the address.
        local = {a[4][0] for a in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET)}
        for ip in sorted(local - {"127.0.0.1"}):
            with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
                sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
                try:
                    sock.bind((ip, 0))
                    sock.sendto(codec.encode(codec.Hello(seq=seq)), (addr, codec.HELLO_PORT))
                except OSError:
                    pass  # adapter down or not broadcast-capable
        seq += 1
        stop.wait(1.0)


def read_udp(port: int, buf: Buffer, stop: threading.Event, stats: dict):
    """SPEC messages from firmware/rx_collector. Counts seq gaps as lost messages."""
    import socket

    codec = _protocol()
    CsiFlags, CsiPacket, DecodeError, Heartbeat, decode = (
        codec.CsiFlags, codec.CsiPacket, codec.DecodeError, codec.Heartbeat, codec.decode)

    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 1 << 20)
    sock.bind(("0.0.0.0", port))
    sock.settimeout(0.5)
    last_seq = {}
    while not stop.is_set():
        try:
            data, _ = sock.recvfrom(2048)
        except socket.timeout:
            continue
        try:
            msg = decode(data)
        except DecodeError:
            stats["bad"] += 1
            continue
        prev = last_seq.get(msg.rx_id)
        if prev is not None:
            gap = (msg.seq - prev - 1) & 0xFFFFFFFF
            if gap < 100_000:  # larger means a reboot or a late packet, not loss
                stats["lost"] += gap
        last_seq[msg.rx_id] = msg.seq
        if isinstance(msg, Heartbeat):
            stats["hb"] = msg
        elif isinstance(msg, CsiPacket):
            if not msg.flags & CsiFlags.VALID:
                stats["invalid"] += 1
            raw = np.asarray(msg.csi, dtype=np.float32)
            amp = np.hypot(raw[1::2], raw[0::2])  # [imag, real]
            if msg.flags & CsiFlags.FIRST_WORD_INVALID:
                amp[:2] = np.nan
            buf.add(msg.esp_time_us, msg.rssi, amp)


def motion_index(t: np.ndarray, amp: np.ndarray, win_s: float = 0.5):
    """Per frame: mean over subcarriers of std/mean over the trailing window.

    ponytail: window is a fixed frame count from the median spacing, so it stretches
    while the rate changes (50 <-> 500 /s); use a time-based window if that matters.
    """
    out = np.full(len(t), np.nan)
    if len(t) < 6:
        return out
    k = max(5, int(round(win_s / np.median(np.diff(t)))))
    if len(t) <= k:
        return out
    a = np.nan_to_num(amp[:, np.isfinite(amp).all(0)]).astype(np.float64)
    c1 = np.cumsum(np.vstack([np.zeros(a.shape[1]), a]), 0)
    c2 = np.cumsum(np.vstack([np.zeros(a.shape[1]), a * a]), 0)
    mean = (c1[k:] - c1[:-k]) / k
    var = np.maximum((c2[k:] - c2[:-k]) / k - mean * mean, 0)
    out[k - 1:] = (np.sqrt(var) / (mean + 1e-6)).mean(1)
    return out


def draw(fig, axes, t, amp, rate, rssi, seconds, extra=""):
    ax_h, ax_m = axes
    t = t - t[-1]  # seconds before now
    keep = t >= -seconds
    t, amp = t[keep], amp[keep]
    ax_h.clear()
    ax_h.imshow(amp.T, aspect="auto", origin="lower", cmap="viridis", interpolation="nearest",
                extent=[t[0], 0, 0, amp.shape[1]], vmin=0, vmax=np.nanpercentile(amp, 99))
    ax_h.set_ylabel("subcarrier")
    ax_m.clear()
    ax_m.plot(t, motion_index(t, amp), lw=1)
    ax_m.set_xlim(-seconds, 0)
    ax_m.set_ylim(0, 0.3)
    ax_m.set_ylabel("motion index")
    ax_m.set_xlabel("seconds (0 = now)")
    fig.suptitle(f"router HE CSI  {rate:.0f} frames/s  RSSI {rssi} dBm  {amp.shape[1]} subcarriers{extra}")


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--port", help="serial port, e.g. COM4")
    ap.add_argument("--baud", type=int, default=921600)
    ap.add_argument("--file", help="read saved CSI_DATA lines instead of a port")
    ap.add_argument("--mac", help="only frames from this MAC (default: any HE frame)")
    ap.add_argument("--seconds", type=float, default=10.0, help="time span shown")
    ap.add_argument("--save", help="append raw CSI_DATA lines to this file")
    ap.add_argument("--png", help="with --file: write one image and exit")
    ap.add_argument("--udp", type=int, metavar="PORT", help="receive SPEC messages from firmware/rx_collector, e.g. 5005")
    ap.add_argument("--hello-to", default="255.255.255.255",
                    help="with --udp: where to broadcast HELLO (e.g. 192.168.50.255 if several network adapters)")
    args = ap.parse_args()
    if not (args.port or args.file or args.udp):
        ap.error("give --port, --udp or --file")

    if args.png:
        import matplotlib
        matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    buf = Buffer(n=int(args.seconds * 600))  # room for 500 /s
    stop = threading.Event()
    stats = {"lost": 0, "bad": 0, "invalid": 0, "hb": None}
    if args.file:
        with open(args.file, encoding="utf-8", errors="replace") as fh:
            for line in fh:
                r = parse_line(line, args.mac)
                if r:
                    buf.add(*r)
    elif args.udp:
        threading.Thread(target=read_udp, daemon=True, args=(args.udp, buf, stop, stats)).start()
        threading.Thread(target=send_hello, daemon=True, args=(args.hello_to, stop)).start()
    else:
        threading.Thread(target=read_serial, daemon=True,
                         args=(args.port, args.baud, buf, args.mac, args.save, stop)).start()

    fig, axes = plt.subplots(2, 1, figsize=(11, 7), sharex=True, gridspec_kw={"height_ratios": [3, 1]})

    if args.file:
        t, amp, _, rssi = buf.snapshot()
        if t is None:
            raise SystemExit("no router HE frames in file")
        rate = (len(t) - 1) / (t[-1] - t[0]) if len(t) > 1 else 0.0
        draw(fig, axes, t, amp, rate, rssi, args.seconds)
        if args.png:
            fig.savefig(args.png, dpi=90)
            print(f"{len(t)} frames, {rate:.0f}/s -> {args.png}")
            return
        plt.show()
        return

    plt.ion()
    plt.show()
    try:
        while plt.fignum_exists(fig.number):
            t, amp, rate, rssi = buf.snapshot()
            extra = ""
            if args.udp:
                hb = stats["hb"]
                extra = f"\nUDP lost {stats['lost']}  invalid {stats['invalid']}  bad {stats['bad']}"
                if hb:
                    extra += f"  | ESP sent {hb.csi_count} dropped {hb.drop_count} up {hb.uptime_s}s"
            if t is not None and len(t) > 1:
                draw(fig, axes, t, amp, rate, rssi, args.seconds, extra)
            else:
                fig.suptitle(f"waiting for router HE CSI on {args.port or f'UDP {args.udp}'} ...{extra}")
            plt.pause(0.2)
    finally:
        stop.set()


if __name__ == "__main__":
    main()
