"""ESP CsiPacket -> CsiFrame."""
from __future__ import annotations

from pi.common.frame import CsiFrame, iq_to_complex
from pi.common.timeutil import WrapUnwrapper
from protocol.codec import CsiFlags, CsiPacket


class EspFrameBuilder:
    """Converts decoded packets to CsiFrame, keeping wrap state per receiver."""

    def __init__(self):
        self._time: dict[int, WrapUnwrapper] = {}
        self._seq: dict[int, WrapUnwrapper] = {}

    def __call__(self, pkt: CsiPacket) -> CsiFrame | None:
        """Returns None for packets the ESP marked invalid."""
        if not pkt.flags & CsiFlags.VALID:
            return None
        t_us = self._time.setdefault(pkt.rx_id, WrapUnwrapper())(pkt.esp_time_us)
        seq = self._seq.setdefault(pkt.rx_id, WrapUnwrapper())(pkt.seq)
        return CsiFrame(
            rx_id=pkt.rx_id,
            t=t_us / 1e6,
            csi=iq_to_complex(pkt.csi, bool(pkt.flags & CsiFlags.FIRST_WORD_INVALID)),
            rssi=float(pkt.rssi),
            seq=seq,
            rate_mode=int(pkt.rate_mode),
            channel=pkt.channel,
            bandwidth_mhz=pkt.bandwidth_mhz,
            meta={"ltf_type": int(pkt.ltf_type), "noise_floor": pkt.noise_floor},
        )
