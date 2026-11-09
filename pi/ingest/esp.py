"""ESP CsiPacket -> CsiFrame."""
from __future__ import annotations

from pi.common.frame import CsiFrame, iq_to_complex
from pi.common.timeutil import WrapUnwrapper
from protocol.codec import CsiFlags, CsiPacket


class EspFrameBuilder:
    """Converts decoded packets to CsiFrame, keeping wrap state per receiver."""

    def __init__(self, drop_beamformed: bool = True):
        # A beamformed frame's CSI includes the router's steering, which it changes by itself: on the home
        # router the empty-room CSI shape of STBC and beamformed frames differed (correlation 0.45-0.89), and
        # keeping STBC frames only halved the empty-room variation (S106). Older receivers never set the flag.
        self.drop_beamformed = drop_beamformed
        self._time: dict[int, WrapUnwrapper] = {}
        self._seq: dict[int, WrapUnwrapper] = {}

    def __call__(self, pkt: CsiPacket) -> CsiFrame | None:
        """Returns None for packets the ESP marked invalid, and for beamformed ones (see __init__)."""
        if not pkt.flags & CsiFlags.VALID:
            return None
        if self.drop_beamformed and pkt.flags & CsiFlags.BEAMFORMED:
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
