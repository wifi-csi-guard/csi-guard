import struct

import numpy as np
import pytest

from pi.common.frame import iq_to_complex
from pi.common.timeutil import U32, WrapUnwrapper
from pi.ingest.esp import EspFrameBuilder
from protocol.codec import (
    MAGIC, CsiFlags, CsiPacket, DecodeError, Heartbeat, Hello, LtfType, MsgType, RateMode, decode, encode,
)


def make_packet(**kw):
    base = dict(
        rx_id=2, seq=7, esp_time_us=123456, rssi=-30, csi=[-9, -20, -5, -21, 3, 4],
        rate_mode=RateMode.HIGH, noise_floor=-95, channel=36, bandwidth_mhz=20,
        ltf_type=LtfType.HE, flags=CsiFlags.VALID,
    )
    base.update(kw)
    return CsiPacket(**base)


def test_csi_roundtrip():
    pkt = make_packet()
    buf = encode(pkt)
    assert len(buf) == 24 + 2 * pkt.n_sub
    assert decode(buf) == pkt


def test_c5_he20_frame_fits_one_message():
    # ESP32-C5 HE20 ping reply: 245 subcarriers, full i8 range (SPEC v1.1)
    csi = [-128, 127] * 245
    pkt = make_packet(csi=csi, channel=161, ltf_type=LtfType.HE)
    buf = encode(pkt)
    assert len(buf) == 514
    assert decode(buf) == pkt


def test_heartbeat_roundtrip():
    hb = Heartbeat(rx_id=1, seq=99, esp_time_us=5, uptime_s=60, csi_count=3000, drop_count=2, ap_rssi=-40)
    buf = encode(hb)
    assert len(buf) == 30
    assert decode(buf) == hb


def test_hello_is_header_only_with_rx_id_zero():
    buf = encode(Hello(seq=7))
    assert len(buf) == 12
    assert struct.unpack_from("<HBBBBHI", buf) == (MAGIC, 1, MsgType.HELLO, 0, 0, 0, 7)
    assert decode(buf) == Hello(seq=7)
    with pytest.raises(DecodeError):
        decode(buf + b"\x00")


def test_header_layout_matches_spec():
    buf = encode(make_packet(seq=0x01020304))
    magic, version, msg_type, rx_id, rate_mode, reserved, seq = struct.unpack_from("<HBBBBHI", buf)
    assert (magic, version, msg_type, rx_id, rate_mode, reserved, seq) == (MAGIC, 1, MsgType.CSI, 2, 1, 0, 0x01020304)


@pytest.mark.parametrize("mutate, msg", [
    (lambda b: b"\x00\x00" + b[2:], "magic"),
    (lambda b: b[:2] + b"\x09" + b[3:], "version"),
    (lambda b: b[:3] + b"\x07" + b[4:], "msg_type"),
    (lambda b: b[:-1], "length"),
    (lambda b: b[:5], "short"),
])
def test_decode_rejects_bad_input(mutate, msg):
    with pytest.raises(DecodeError):
        decode(mutate(encode(make_packet())))


def test_iq_order_is_imag_then_real():
    c = iq_to_complex([1, 2, 3, 4])
    np.testing.assert_allclose(c, [2 + 1j, 4 + 3j])


def test_first_word_invalid_marks_two_subcarriers_nan():
    c = iq_to_complex([1, 2, 3, 4, 5, 6], first_word_invalid=True)
    assert np.isnan(c[:2]).all() and c[2] == 6 + 5j


def test_unwrapper_handles_wrap_and_late_packet():
    u = WrapUnwrapper()
    assert u(U32 - 10) == U32 - 10
    assert u(5) == U32 + 5  # wrapped
    assert u(U32 - 3) == U32 - 3  # late packet from before the wrap
    assert u(20) == U32 + 20


def test_frame_builder_drops_invalid_and_unwraps_per_receiver():
    build = EspFrameBuilder()
    assert build(make_packet(flags=CsiFlags.NONE)) is None
    f1 = build(make_packet(rx_id=1, esp_time_us=U32 - 1_000_000))
    f2 = build(make_packet(rx_id=1, esp_time_us=1_000_000))
    f3 = build(make_packet(rx_id=3, esp_time_us=1_000_000))
    assert f2.t - f1.t == pytest.approx(2.0)
    assert f3.t == pytest.approx(1.0)  # other receiver has its own timeline
    assert f1.n_sub == 3 and f1.csi.dtype == np.complex64


def test_frame_builder_drops_beamformed_frames_unless_asked():
    bf = make_packet(flags=CsiFlags.VALID | CsiFlags.BEAMFORMED | CsiFlags.BEAM_CHANGE)
    stbc = make_packet(flags=CsiFlags.VALID | CsiFlags.STBC | CsiFlags.BEAM_CHANGE)
    assert EspFrameBuilder()(bf) is None and EspFrameBuilder()(stbc) is not None
    assert EspFrameBuilder(drop_beamformed=False)(bf) is not None
    assert decode(encode(bf)).flags == bf.flags  # the new bits survive the wire format
