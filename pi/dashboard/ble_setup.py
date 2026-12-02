"""Wi-Fi setup of receivers over Bluetooth, from the dashboard (laptop or Raspberry Pi).

A receiver without a working Wi-Fi advertises as PROV_CARE_<A/B/C> for 3 minutes (firmware
main.c provision_over_ble). This speaks the same protocol as Espressif's ESP BLE Provisioning app
and esp_prov.py (network_provisioning component):

- GATT: every endpoint is a characteristic named by its 0x2901 user description
  ("prov-session", "prov-config"); write the request, read the response
- security 1: X25519 key exchange; shared key XOR sha256(proof of possession); AES-256-CTR with the
  device's random as the counter block. One cipher stream for the whole session, both directions,
  in message order (the device does the same)
- messages: protocomm protobuf (session.proto, sec1.proto, network_config.proto). Only a few small
  ones are needed, so they are encoded here by hand instead of depending on generated code

The Wi-Fi password goes to the boards only: it is never stored, logged or returned.
"""
from __future__ import annotations

import asyncio
import hashlib
import platform
import re
import subprocess
import threading
import time
from typing import Callable

PREFIX = "PROV_CARE_"
POP = b"wificare"  # firmware PROV_POP
STEPS = ("연결", "보안 연결", "Wi-Fi 전송", "Wi-Fi 연결 확인")
STATUS_POLL_S = 45  # joining can be slow while Bluetooth shares the radio
KEEP_FOUND_S = 90  # a board spends ~20 s of every cycle retrying its old Wi-Fi: keep it listed meanwhile


# ---------- minimal protobuf (varint and length-delimited fields only) ----------
def _varint(n: int) -> bytes:
    out = bytearray()
    while True:
        b, n = n & 0x7F, n >> 7
        out.append(b | (0x80 if n else 0))
        if not n:
            return bytes(out)


def pb(*fields: tuple[int, int | bytes]) -> bytes:
    """Encode (field number, int | bytes) pairs; bytes are length-delimited (strings, sub-messages)."""
    out = bytearray()
    for num, val in fields:
        if isinstance(val, int):
            out += _varint(num << 3) + _varint(val)
        else:
            out += _varint(num << 3 | 2) + _varint(len(val)) + val
    return bytes(out)


def unpb(buf: bytes) -> dict[int, int | bytes]:
    """Decode a message into {field number: value} (last value wins; enough for these messages)."""
    out, i = {}, 0

    def varint():
        nonlocal i
        n = shift = 0
        while True:
            b = buf[i]
            i += 1
            n |= (b & 0x7F) << shift
            shift += 7
            if not b & 0x80:
                return n

    while i < len(buf):
        key = varint()
        num, wt = key >> 3, key & 7
        if wt == 0:
            out[num] = varint()
        elif wt == 2:
            n = varint()
            out[num] = buf[i:i + n]
            i += n
        elif wt == 5:
            i += 4
        elif wt == 1:
            i += 8
        else:
            raise ValueError(f"unsupported wire type {wt}")
    return out


# ---------- security 1 session ----------
class Session:
    """Client side of protocomm security 1."""

    def __init__(self, pop: bytes = POP):
        from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey
        from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat
        self.pop = pop
        self._priv = X25519PrivateKey.generate()
        self.pub = self._priv.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw)
        self._cipher = None
        self._dev_pub = b""

    def cmd0(self) -> bytes:  # SessionData{sec_ver=1, sec1{msg=Session_Command0, sc0{client_pubkey}}}
        return pb((2, 1), (11, pb((1, 0), (20, pb((1, self.pub))))))

    def resp0(self, data: bytes) -> bytes:
        from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PublicKey
        from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
        sr0 = unpb(unpb(unpb(data).get(11, b"")).get(21, b""))
        if sr0.get(1, 0):
            raise RuntimeError(f"보안 연결 거부 (status {sr0[1]})")
        self._dev_pub, dev_random = sr0.get(2, b""), sr0.get(3, b"")
        shared = self._priv.exchange(X25519PublicKey.from_public_bytes(self._dev_pub))
        if self.pop:
            digest = hashlib.sha256(self.pop).digest()
            shared = bytes(a ^ b for a, b in zip(shared, digest))
        self._cipher = Cipher(algorithms.AES(shared), modes.CTR(dev_random)).encryptor()
        # SessionData{sec_ver=1, sec1{msg=Session_Command1, sc1{client_verify_data}}}
        return pb((2, 1), (11, pb((1, 2), (22, pb((2, self._cipher.update(self._dev_pub)))))))

    def resp1(self, data: bytes) -> None:
        sr1 = unpb(unpb(unpb(data).get(11, b"")).get(23, b""))
        if sr1.get(1, 0) or self._cipher.update(sr1.get(3, b"")) != self.pub:
            raise RuntimeError("보안 연결 실패: 코드(wificare)가 다른 펌웨어일 수 있습니다")

    def crypt(self, data: bytes) -> bytes:  # the same stream encrypts requests and decrypts responses
        return self._cipher.update(data)


# NetworkConfigPayload messages (network_config.proto)
def set_wifi(ssid: str, password: str) -> bytes:
    return pb((1, 2), (12, pb((1, ssid.encode()), (2, password.encode()))))


APPLY_WIFI = pb((1, 4), (14, b""))
GET_STATUS = pb((1, 0), (10, b""))
STATES = {0: "connected", 1: "connecting", 2: "disconnected", 3: "failed"}
FAIL_REASON = {0: "비밀번호가 틀렸습니다", 1: "그 이름의 Wi-Fi를 찾지 못했습니다"}


def parse_status(data: bytes) -> tuple[str, str | None]:
    st = unpb(unpb(data).get(11, b""))
    state = STATES.get(st.get(2, 0), "unknown")
    return state, (FAIL_REASON.get(st.get(10, 0)) if state == "failed" else None)


def rx_of(name: str) -> int | None:
    m = re.fullmatch(PREFIX + r"([A-Z])", name or "")
    return ord(m.group(1)) - ord("A") + 1 if m else None


def current_ssid() -> str | None:
    """The Wi-Fi this computer is on (the receivers should join the same one); None if unknown."""
    try:
        if platform.system() == "Windows":
            out = subprocess.run(["netsh", "wlan", "show", "interfaces"], capture_output=True, timeout=5).stdout
            m = re.search(rb"^\s*SSID\s*:\s*(.+?)\s*$", out, re.M)
            return m.group(1).decode("utf-8", "replace") if m else None
        out = subprocess.run(["iwgetid", "-r"], capture_output=True, text=True, timeout=5).stdout.strip()
        return out or None
    except (OSError, subprocess.SubprocessError):
        return None


# ---------- Bluetooth ----------
async def scan(seconds: float = 5.0) -> list[dict]:
    import bleak
    found = await bleak.BleakScanner.discover(timeout=seconds, return_adv=True)
    out = []
    for dev, adv in found.values():
        name = adv.local_name or dev.name or ""
        if name.startswith(PREFIX):
            out.append({"name": name, "address": dev.address, "rssi": adv.rssi, "rx_id": rx_of(name)})
    return sorted(out, key=lambda d: d["name"])


async def provision(address: str, ssid: str, password: str, step: Callable[[str], None]) -> dict:
    import bleak
    step(STEPS[0])
    async with bleak.BleakClient(address, timeout=15) as client:
        if platform.system() == "Windows":  # as esp_prov does; harmless if already paired
            try:
                await client.pair()
            except Exception:
                pass
        chars = {}
        for service in client.services:
            for ch in service.characteristics:
                for d in ch.descriptors:
                    if "2901" in d.uuid[:8]:
                        chars[bytes(await client.read_gatt_descriptor(d.handle)).decode("latin-1").lower()] = ch

        async def send(endpoint: str, data: bytes) -> bytes:
            ch = chars.get(endpoint)
            if ch is None:
                raise RuntimeError(f"'{endpoint}' 엔드포인트가 없습니다 (설정 모드가 아닌 것 같습니다)")
            await client.write_gatt_char(ch, data, response=True)
            return bytes(await client.read_gatt_char(ch))

        step(STEPS[1])
        s = Session()
        s.resp1(await send("prov-session", s.resp0(await send("prov-session", s.cmd0()))))
        step(STEPS[2])
        resp = unpb(s.crypt(await send("prov-config", s.crypt(set_wifi(ssid, password)))))
        if unpb(resp.get(13, b"")).get(1, 0):
            return {"ok": False, "error": "보드가 Wi-Fi 정보를 받지 않았습니다"}
        resp = unpb(s.crypt(await send("prov-config", s.crypt(APPLY_WIFI))))
        if unpb(resp.get(15, b"")).get(1, 0):
            return {"ok": False, "error": "보드가 Wi-Fi 적용을 거부했습니다"}
        step(STEPS[3])
        for _ in range(STATUS_POLL_S):
            await asyncio.sleep(1)
            try:
                state, reason = parse_status(s.crypt(await send("prov-config", s.crypt(GET_STATUS))))
            except Exception:  # the board restarts as soon as it has joined: the link drops
                return {"ok": True, "note": "연결 후 재시작"}
            if state == "connected":
                return {"ok": True}
            if state == "failed":
                return {"ok": False, "error": reason or "Wi-Fi 연결 실패"}
        return {"ok": False, "error": "응답 시간 초과 · 다시 '연결'을 눌러 주세요"}


class BleJob:
    """Scan and setup in the background (Bluetooth calls take seconds); the page polls `snapshot`."""

    def __init__(self):
        self._lock = threading.Lock()
        self.scanning = self.running = False
        self.scanned = False  # a scan has finished at least once
        self.found: list[dict] = []
        self._seen: dict[str, tuple[dict, float]] = {}  # address -> (device, last seen)
        self.items: list[dict] = []  # one per board being set up: name, step, result
        self.error: str | None = None

    def scan(self) -> bool:
        with self._lock:
            if self.scanning or self.running:
                return False
            self.scanning, self.error = True, None

        def work():
            try:
                now = time.monotonic()
                for d in asyncio.run(scan()):
                    self._seen[d["address"]] = (d, now)
                self._seen = {a: v for a, v in self._seen.items() if now - v[1] < KEEP_FOUND_S}
                self.found = sorted((v[0] for v in self._seen.values()), key=lambda d: d["name"])
            except Exception as e:
                self.error = f"블루투스를 쓸 수 없습니다: {e}"
            finally:
                self.scanning, self.scanned = False, True

        threading.Thread(target=work, daemon=True).start()
        return True

    def setup(self, addresses: list[str], ssid: str, password: str,
              on_done: Callable[[dict, dict], None] | None = None) -> bool:
        targets = [d for d in self.found if d["address"] in addresses]
        with self._lock:
            if self.scanning or self.running or not targets:
                return False
            self.running, self.error = True, None
            self.items = [{"name": d["name"], "rx_id": d["rx_id"], "step": None, "result": None} for d in targets]

        def work():
            try:
                for dev, item in zip(targets, self.items):  # one at a time: one Bluetooth link
                    try:
                        res = asyncio.run(provision(dev["address"], ssid, password,
                                                    lambda s, item=item: item.update(step=s)))
                    except Exception as e:
                        res = {"ok": False, "error": f"{type(e).__name__}: {e}"}
                    item["result"] = res
                    if on_done:
                        on_done(dev, res)
            finally:
                self.running = False

        threading.Thread(target=work, daemon=True).start()
        return True

    def snapshot(self) -> dict:
        return {"scanning": self.scanning, "scanned": self.scanned, "running": self.running, "found": self.found, "items": self.items,
                "steps": list(STEPS), "error": self.error}
