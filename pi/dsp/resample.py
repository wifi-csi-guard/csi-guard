"""Resample an irregular CsiRecording onto a uniform time grid.

CSI arrives whenever a packet arrives, so spacing is uneven (and the adaptive
rate switches between 50 and 500 /s). FFT/STFT and the models need a fixed
rate, so everything is resampled to `rate_hz` first.

Amplitude is interpolated linearly, and the output CSI is that amplitude (phase
0). ESP32 phase is random from packet to packet (no common clock), so
interpolating complex values would shrink the amplitude between two packets by
a random amount and look like motion. Every model uses amplitude only. Grid
points that fall inside a gap longer than `max_gap_s` are set to NaN instead of
being made up.
"""
from __future__ import annotations

import numpy as np

from pi.common.frame import CsiRecording
from pi.config import DEFAULT_RESAMPLE, ResampleConfig


def _interp_columns(t_new: np.ndarray, t: np.ndarray, values: np.ndarray) -> np.ndarray:
    """np.interp per column, skipping NaN samples; all-NaN columns stay NaN."""
    out = np.full((t_new.size, values.shape[1]), np.nan, dtype=np.float32)
    for j in range(values.shape[1]):
        col = values[:, j]
        ok = np.isfinite(col)
        if ok.sum() >= 2:
            out[:, j] = np.interp(t_new, t[ok], col[ok])
    return out


def resample(rec: CsiRecording, cfg: ResampleConfig = DEFAULT_RESAMPLE) -> CsiRecording:
    if len(rec) < 2:
        raise ValueError("need at least 2 samples to resample")
    if np.any(np.diff(rec.t) <= 0):
        raise ValueError("t must be strictly increasing")

    step = 1.0 / cfg.rate_hz
    t_new = rec.t[0] + np.arange(int(np.floor(rec.duration / step + 1e-9)) + 1) * step

    amp = _interp_columns(t_new, rec.t, np.abs(rec.csi))
    rssi = np.interp(t_new, rec.t, rec.rssi).astype(np.float32)

    # mark grid points whose surrounding input samples are too far apart
    right = np.clip(np.searchsorted(rec.t, t_new, side="left"), 1, len(rec) - 1)
    gap = rec.t[right] - rec.t[right - 1]
    exact = np.isclose(rec.t[right - 1], t_new) | np.isclose(rec.t[right], t_new)
    in_gap = (gap > cfg.max_gap_s) & ~exact
    amp[in_gap] = np.nan
    rssi[in_gap] = np.nan

    meta = dict(rec.meta)
    meta.update(resample_hz=cfg.rate_hz, gap_fraction=float(in_gap.mean()))
    return CsiRecording(
        rx_id=rec.rx_id, t=t_new, csi=amp.astype(np.complex64), rssi=rssi, meta=meta,
    )
