"""HELLO broadcast so receivers find the Pi without an IP setting (SPEC v1.2).

Every `interval_s` a 12-byte HELLO goes to 255.255.255.255:5006. ESPs send
CSI and HEARTBEAT to the IP the last HELLO came from.

Windows sends a 255.255.255.255 broadcast out of one adapter only (often a
WSL or VPN one), so the HELLO is sent once from every local IPv4 address.
"""
from __future__ import annotations

import socket
import threading

from protocol.codec import HELLO_PORT, Hello, encode


def local_ipv4() -> list[str]:
    """Local IPv4 addresses except loopback. Re-read each time in case DHCP changed them."""
    try:
        infos = socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET)
    except OSError:
        return []
    return sorted({a[4][0] for a in infos} - {"127.0.0.1"})


def send_hello(seq: int, addr: str = "255.255.255.255", port: int = HELLO_PORT,
               sources: list[str] | None = None) -> int:
    """Sends one HELLO from each source address. Returns how many sends worked."""
    data = encode(Hello(seq=seq))
    sent = 0
    for ip in local_ipv4() if sources is None else sources:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
            try:
                sock.bind((ip, 0))
                sock.sendto(data, (addr, port))
                sent += 1
            except OSError:
                pass  # adapter down or not broadcast-capable
    return sent


class HelloBroadcaster(threading.Thread):
    def __init__(self, interval_s: float = 1.0, addr: str = "255.255.255.255", port: int = HELLO_PORT,
                 sources: list[str] | None = None):
        super().__init__(daemon=True)
        self.interval_s, self.addr, self.port, self.sources = interval_s, addr, port, sources
        self.seq = 0
        self.last_sent = 0  # adapters reached by the last round; 0 means no network
        self.stopped = threading.Event()

    def run(self) -> None:
        while not self.stopped.is_set():
            self.last_sent = send_hello(self.seq, self.addr, self.port, self.sources)
            self.seq = (self.seq + 1) & 0xFFFFFFFF
            self.stopped.wait(self.interval_s)

    def stop(self) -> None:
        self.stopped.set()
