"""ESP -> Pi message encode/decode (v1.1, wire format version 1). See protocol/SPEC.md.

Pure stdlib so it can also run in small tools. Keep in sync with csi_packet.h.
"""
from __future__ import annotations

import struct
from dataclasses import dataclass, field
from enum import IntEnum, IntFlag

MAGIC = 0xC51A
VERSION = 1
UDP_PORT = 5005
HELLO_PORT = 5006  # Pi -> ESP broadcast, tells receivers where to send

_HEADER = struct.Struct("<HBBBBHI")  # magic, version, msg_type, rx_id, rate_mode, reserved, seq
_CSI_BODY = struct.Struct("<IbbBBBBH")  # esp_time_us, rssi, noise_floor, channel, bw, ltf, flags, n_sub
_HEARTBEAT_BODY = struct.Struct("<IIIIbB")  # esp_time_us, uptime_s, csi_count, drop_count, ap_rssi, reserved


class MsgType(IntEnum):
    CSI = 1
    HEARTBEAT = 2
    HELLO = 3


class RateMode(IntEnum):
    LOW = 0  # 50 /s
    HIGH = 1  # 500 /s


class LtfType(IntEnum):
    LLTF = 0
    HT = 1
    VHT = 2
    HE = 3
    UNKNOWN = 255


class CsiFlags(IntFlag):
    NONE = 0
    VALID = 1 << 0
    FIRST_WORD_INVALID = 1 << 1
    BEAMFORMED = 1 << 2  # HE-SU frame sent with beamforming (HE-SIG-A2 B10): CSI includes the steering
    STBC = 1 << 3  # HE-SIG-A2 B9
    BEAM_CHANGE = 1 << 4  # HE-SIG-A1 B1


class DecodeError(ValueError):
    pass


@dataclass
class CsiPacket:
    rx_id: int
    seq: int
    esp_time_us: int
    rssi: int
    csi: list[int]  # 2 * n_sub values, [imag, real] per subcarrier
    rate_mode: RateMode = RateMode.LOW
    noise_floor: int = 0
    channel: int = 0
    bandwidth_mhz: int = 20
    ltf_type: LtfType = LtfType.UNKNOWN
    flags: CsiFlags = CsiFlags.VALID

    @property
    def n_sub(self) -> int:
        return len(self.csi) // 2


@dataclass
class Heartbeat:
    rx_id: int
    seq: int
    esp_time_us: int
    uptime_s: int
    csi_count: int
    drop_count: int
    ap_rssi: int
    rate_mode: RateMode = RateMode.LOW


@dataclass
class Hello:
    """Pi -> ESP, header only. Receivers send to the IP this came from."""

    seq: int


def _header(msg_type: MsgType, rx_id: int, rate_mode: RateMode, seq: int) -> bytes:
    return _HEADER.pack(MAGIC, VERSION, msg_type, rx_id, rate_mode, 0, seq & 0xFFFFFFFF)


def encode(msg: CsiPacket | Heartbeat | Hello) -> bytes:
    if isinstance(msg, CsiPacket):
        if len(msg.csi) % 2:
            raise ValueError("csi must hold [imag, real] pairs")
        body = _CSI_BODY.pack(
            msg.esp_time_us & 0xFFFFFFFF, msg.rssi, msg.noise_floor, msg.channel,
            msg.bandwidth_mhz, msg.ltf_type, msg.flags, msg.n_sub,
        )
        return _header(MsgType.CSI, msg.rx_id, msg.rate_mode, msg.seq) + body + struct.pack(f"<{len(msg.csi)}b", *msg.csi)
    if isinstance(msg, Heartbeat):
        body = _HEARTBEAT_BODY.pack(
            msg.esp_time_us & 0xFFFFFFFF, msg.uptime_s, msg.csi_count, msg.drop_count, msg.ap_rssi, 0,
        )
        return _header(MsgType.HEARTBEAT, msg.rx_id, msg.rate_mode, msg.seq) + body
    if isinstance(msg, Hello):
        return _header(MsgType.HELLO, 0, RateMode.LOW, msg.seq)
    raise TypeError(f"cannot encode {type(msg).__name__}")


def decode(buf: bytes) -> CsiPacket | Heartbeat | Hello:
    if len(buf) < _HEADER.size:
        raise DecodeError(f"too short for header: {len(buf)} bytes")
    magic, version, msg_type, rx_id, rate_mode, _, seq = _HEADER.unpack_from(buf)
    if magic != MAGIC:
        raise DecodeError(f"bad magic 0x{magic:04X}")
    if version != VERSION:
        raise DecodeError(f"unsupported version {version}")

    if msg_type == MsgType.CSI:
        need = _HEADER.size + _CSI_BODY.size
        if len(buf) < need:
            raise DecodeError(f"too short for CSI body: {len(buf)} bytes")
        t, rssi, nf, ch, bw, ltf, flags, n_sub = _CSI_BODY.unpack_from(buf, _HEADER.size)
        if len(buf) != need + 2 * n_sub:
            raise DecodeError(f"length {len(buf)} does not match n_sub={n_sub}")
        csi = list(struct.unpack_from(f"<{2 * n_sub}b", buf, need))
        return CsiPacket(
            rx_id=rx_id, seq=seq, esp_time_us=t, rssi=rssi, csi=csi, rate_mode=RateMode(rate_mode),
            noise_floor=nf, channel=ch, bandwidth_mhz=bw,
            ltf_type=LtfType(ltf) if ltf in LtfType._value2member_map_ else LtfType.UNKNOWN,
            flags=CsiFlags(flags),
        )

    if msg_type == MsgType.HEARTBEAT:
        if len(buf) != _HEADER.size + _HEARTBEAT_BODY.size:
            raise DecodeError(f"bad HEARTBEAT length {len(buf)}")
        t, up, n_csi, n_drop, ap_rssi, _ = _HEARTBEAT_BODY.unpack_from(buf, _HEADER.size)
        return Heartbeat(
            rx_id=rx_id, seq=seq, esp_time_us=t, uptime_s=up, csi_count=n_csi,
            drop_count=n_drop, ap_rssi=ap_rssi, rate_mode=RateMode(rate_mode),
        )

    if msg_type == MsgType.HELLO:
        if len(buf) != _HEADER.size:
            raise DecodeError(f"bad HELLO length {len(buf)}")
        return Hello(seq=seq)

    raise DecodeError(f"unknown msg_type {msg_type}")
