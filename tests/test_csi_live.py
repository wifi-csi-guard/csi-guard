import importlib.util
from pathlib import Path

import numpy as np

_spec = importlib.util.spec_from_file_location(
    "csi_live", Path(__file__).resolve().parents[1] / "firmware" / "tools" / "csi_live.py")
csi_live = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(csi_live)


def line(rx_format=4, length=490, first_word=0, values=None, mac="58:11:22:4f:a9:84"):
    values = values if values is not None else [3, 4] * (length // 2)  # imag 3, real 4 -> |.| = 5
    data = ",".join(str(v) for v in values)
    return (f"CSI_DATA,7,{mac},-45,11,-98,0,0,161,116481032,92,{rx_format},{length},{first_word},"
            f"\"[{data}]\"\n")


def test_parse_line_keeps_only_router_he_frames():
    t_us, rssi, amp = csi_live.parse_line(line())
    assert (t_us, rssi, amp.shape) == (116481032, -45, (245,))
    np.testing.assert_allclose(amp, 5.0)
    assert csi_live.parse_line(line(rx_format=1, length=106)) is None  # legacy beacon
    assert csi_live.parse_line(line(), mac="aa:bb:cc:dd:ee:ff") is None
    assert csi_live.parse_line(line(values=[1, 2] * 100)) is None  # cut line
    assert csi_live.parse_line("I (14252) wifi:connected") is None
    assert np.isnan(csi_live.parse_line(line(first_word=1))[2][:2]).all()


def test_motion_index_is_zero_when_still_and_rises_with_change():
    t = np.arange(200) * 0.01
    amp = np.full((200, 245), 28.0)
    amp[150:] += np.sin(np.arange(50))[:, None] * 5  # movement in the last 0.5 s
    m = csi_live.motion_index(t, amp)
    assert np.isnan(m[:49]).all()
    assert np.allclose(m[49:150], 0, atol=1e-6)
    assert m[-1] > 0.05
