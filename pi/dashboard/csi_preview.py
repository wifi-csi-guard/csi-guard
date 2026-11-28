"""Downsampled CSI amplitude for the dashboard's signal tab.

The page draws, per receiver, a heatmap (time x subcarrier group) and a motion
index line, like firmware/tools/csi_live.py but in the browser, so the signal can
be checked while the dashboard holds UDP 5005.

To keep the JSON small, amplitudes are averaged into `rate_hz` time bins and at
most `max_cols` subcarrier groups, scaled to bytes (0 = no data) and base64-encoded.
Amplitude, not complex CSI, is averaged: ESP phase is random per packet.
"""
from __future__ import annotations

import base64
import warnings

import numpy as np


def _motion(a: np.ndarray, k: int) -> np.ndarray:
    """Per frame: mean over columns of std/mean over the last k frames (NaN until k frames)."""
    out = np.full(len(a), np.nan)
    if len(a) < k:
        return out
    x = np.nan_to_num(a).astype(np.float64)
    c1 = np.cumsum(np.vstack([np.zeros(x.shape[1]), x]), 0)
    c2 = np.cumsum(np.vstack([np.zeros(x.shape[1]), x * x]), 0)
    mean = (c1[k:] - c1[:-k]) / k
    var = np.maximum((c2[k:] - c2[:-k]) / k - mean * mean, 0)
    out[k - 1:] = (np.sqrt(var) / (mean + 1e-6)).mean(1)
    return out


def preview(core, now: float, seconds: float = 10.0, rate_hz: float = 20.0, max_cols: int = 48,
            motion_win_s: float = 0.5, with_img: bool = True) -> dict:
    """{"rx": {"<id>": {rows, cols, n_sub, seconds, img (base64 uint8 rows x cols), motion [rows]}}}

    with_img=False leaves out `img` (the status tab only draws the motion index)."""
    out = {}
    nb = int(round(seconds * rate_hz))
    for rx_id, st in sorted(list(core.receivers.items())):
        frames = list(st.frames)  # one C-level copy: the detector thread keeps appending
        frames = [f for f in frames if now - f.meta["host_t"] <= seconds]
        if len(frames) < 2:
            continue
        n_sub = frames[-1].n_sub
        frames = [f for f in frames if f.n_sub == n_sub]  # a format change restarts the picture
        ht = np.array([f.meta["host_t"] for f in frames]) - now  # seconds before now (Pi clock: columns line up)
        amp = np.abs(np.stack([f.csi for f in frames]).astype(np.complex64))

        group = int(np.ceil(n_sub / max_cols))
        cols = int(np.ceil(n_sub / group))
        padded = np.pad(amp, ((0, 0), (0, cols * group - n_sub)), constant_values=np.nan)
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", RuntimeWarning)  # all-NaN groups (invalid first word) stay NaN
            a = np.nanmean(padded.reshape(len(frames), cols, group), axis=2)

        dt = np.median(np.diff(ht)) if len(ht) > 1 else 0.01
        frame_motion = _motion(a, max(5, int(round(motion_win_s / max(dt, 1e-3)))))

        idx = np.floor((ht + seconds) * rate_hz).astype(int)
        keep = (idx >= 0) & (idx < nb)
        sums = np.zeros((nb, cols))
        counts = np.zeros(nb)
        np.add.at(sums, idx[keep], np.nan_to_num(a[keep]))
        np.add.at(counts, idx[keep], 1)
        img = np.full((nb, cols), np.nan)
        have = counts > 0
        img[have] = sums[have] / counts[have, None]

        motion = [None] * nb  # last frame's motion index in each bin
        for i, m in zip(idx[keep], frame_motion[keep]):
            motion[i] = None if np.isnan(m) else round(float(m), 3)
        if not with_img:
            out[str(rx_id)] = {"rows": nb, "n_sub": n_sub, "seconds": seconds, "motion": motion}
            continue

        finite = np.isfinite(img) & (img > 0)
        vmax = float(np.percentile(img[finite], 99)) if finite.any() else 1.0
        q = np.zeros((nb, cols), np.uint8)  # 0 = no data
        q[finite] = (np.clip(img[finite] / vmax, 0, 1) * 254 + 1).astype(np.uint8)
        out[str(rx_id)] = {"rows": nb, "cols": cols, "n_sub": n_sub, "seconds": seconds,
                           "img": base64.b64encode(q.tobytes()).decode(), "motion": motion}
    return {"rx": out}
