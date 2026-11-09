import os
from pathlib import Path

import numpy as np
import pytest

from pi.common.frame import CsiFrame, CsiRecording
from pi.common.timeutil import U32
from pi.config import ResampleConfig
from pi.dsp.resample import resample
from pi.ingest import wifall

HEADER = (
    "type,seq,timestamp,taget_seq,taget,mac,rssi,rate,sig_mode,mcs,cwb,smoothing,not_sounding,"
    "aggregation,stbc,fec_coding,sgi,noise_floor,ampdu_cnt,channel_primary,channel_secondary,"
    "local_timestamp,ant,sig_len,rx_state,len,first_word_invalid,data\n"
)


def row(seq, local_us, data, rssi=-30, fwi=0):
    vals = ", ".join(str(v) for v in data)
    return (
        f"CSI_DATA,{seq},2023-11-12 21:21:03.546,1,fall,d4:da:21:98:07:d9,{rssi},11,0,0,0,0,0,0,0,0,0,"
        f"-99,0,12,2,{local_us},0,37,0,{len(data)},{fwi},\"[{vals}]\"\n"
    )


def write_clip(path: Path, rows):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(HEADER + "".join(rows), encoding="utf-8")


def test_load_file_parses_iq_unwraps_time_and_drops_bad_rows(tmp_path):
    f = tmp_path / "clip.csv"
    write_clip(f, [
        row(1, U32 - 20_000, [1, 2, 3, 4]),
        row(2, U32 - 10_000, [5, 6, 7, 8]),
        row(3, 5_000, [9, 10, 11, 12]),  # counter wrapped
        row(4, 15_000, [1, 2]),  # wrong length -> dropped
        row(5, 15_000, [1, 1, 1, 1]),
        row(6, 15_000, [2, 2, 2, 2]),  # duplicate time -> dropped
    ])
    rec = wifall.load_file(f)
    np.testing.assert_allclose(rec.t, [0.0, 0.01, 0.025, 0.035])
    np.testing.assert_allclose(rec.csi[0], [2 + 1j, 4 + 3j])  # [imag, real]
    assert rec.meta["dropped_rows"] == 2
    assert rec.n_sub == 2 and rec.csi.dtype == np.complex64


def test_iter_clips_lowercases_actions_and_maps_states(tmp_path):
    for person, action in [("ID0", "Jump"), ("ID0", "fall"), ("ID1", "sit")]:
        write_clip(tmp_path / person / action / "a.csv", [row(1, 0, [1, 2]), row(2, 10_000, [3, 4])])
    clips = list(wifall.iter_clips(tmp_path))
    assert [(c.person, c.action, c.state) for c in clips] == [
        ("ID0", "fall", "fall"), ("ID0", "jump", "moving"), ("ID1", "sit", "still"),
    ]
    assert clips[0].recording.meta["state"] == "fall"


def test_iter_clips_rejects_unknown_action(tmp_path):
    write_clip(tmp_path / "ID0" / "dance" / "a.csv", [row(1, 0, [1, 2])])
    with pytest.raises(ValueError):
        list(wifall.iter_clips(tmp_path))


def make_rec(t, values):
    v = np.asarray(values, dtype=np.complex64).reshape(len(t), -1)
    return CsiRecording(rx_id=1, t=np.asarray(t, float), csi=v, rssi=np.full(len(t), -30, np.float32))


def test_resample_uniform_grid_and_linear_values():
    rec = make_rec([0.0, 0.013, 0.031, 0.05], [0, 1.3 + 2.6j, 3.1 + 6.2j, 5 + 10j])  # amplitude = 100*t*|1+2j|
    out = resample(rec, ResampleConfig(rate_hz=100))
    np.testing.assert_allclose(out.t, [0, 0.01, 0.02, 0.03, 0.04, 0.05])
    np.testing.assert_allclose(out.csi[:, 0], 100 * out.t * abs(1 + 2j), atol=1e-5)


def test_resample_keeps_amplitude_when_phase_jumps():
    # ESP phase is random per packet: same amplitude 10, opposite phase -> stays 10 in between
    rec = make_rec([0.0, 0.02], [10, -10])
    out = resample(rec, ResampleConfig(rate_hz=100))
    np.testing.assert_allclose(np.abs(out.csi[:, 0]), [10, 10, 10], atol=1e-5)
    assert out.meta["gap_fraction"] == 0


def test_resample_marks_long_gap_as_nan_but_keeps_edges():
    rec = make_rec([0.0, 0.01, 0.5, 0.51], [1, 1, 1, 1])
    out = resample(rec, ResampleConfig(rate_hz=100, max_gap_s=0.2))
    nan = np.isnan(out.csi[:, 0])
    assert not nan[[0, 1, -2, -1]].any()  # real samples at gap edges stay
    assert nan[2:-2].all()
    assert 0 < out.meta["gap_fraction"] < 1


def test_resample_keeps_all_nan_subcarrier_nan():
    rec = make_rec([0, 0.01, 0.02], [[np.nan, 1], [np.nan, 2], [np.nan, 3]])
    out = resample(rec, ResampleConfig(rate_hz=200))
    assert np.isnan(out.csi[:, 0]).all() and np.isfinite(out.csi[:, 1]).all()


def test_recording_from_frames():
    frames = [CsiFrame(rx_id=2, t=i * 0.01, csi=np.ones(3, np.complex64), rssi=-30) for i in range(4)]
    rec = CsiRecording.from_frames(frames, meta={"label": "x"})
    assert len(rec) == 4 and rec.n_sub == 3 and rec.rx_id == 2


WIFALL_ROOT = Path(__file__).resolve().parents[1] / "data" / "raw" / "wifall" / "WiFall"


@pytest.mark.skipif(not WIFALL_ROOT.exists(), reason="WiFall not downloaded")
def test_real_wifall_first_clip_loads_and_resamples():
    clip = next(wifall.iter_clips(WIFALL_ROOT))
    out = resample(clip.recording)
    assert clip.recording.n_sub == 52
    assert np.all(np.diff(out.t) > 0) and out.csi.shape[1] == 52
