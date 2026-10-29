"""Split a resampled CsiRecording into fixed-length windows.

Both models (feature-based and deep learning) decide one state per window, so
they share this step. Input must already be on a uniform grid (pi.dsp.resample).

Labels come from segments `(start_s, end_s, label)` on the recording's time
axis. A WiFall clip is one segment covering the whole clip; collected data will
have several segments from the labeling tool.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Sequence

import numpy as np

from pi.common.frame import CsiRecording
from pi.config import DEFAULT_WINDOW, WindowConfig

Segment = tuple[float, float, str]


@dataclass
class Windows:
    rx_id: int
    t0: np.ndarray  # float64, shape (n_win,), start time of each window
    x: np.ndarray  # complex64, shape (n_win, n_samples, n_sub)
    rate_hz: float

    def __len__(self) -> int:
        return self.t0.shape[0]

    @property
    def length_s(self) -> float:
        return self.x.shape[1] / self.rate_hz


def window_size(rate_hz: float, cfg: WindowConfig = DEFAULT_WINDOW) -> tuple[int, int]:
    """(samples per window, hop in samples)."""
    n = int(round(cfg.length_s * rate_hz))
    hop = max(1, int(round(n * (1.0 - cfg.overlap))))
    return n, hop


def make_windows(rec: CsiRecording, cfg: WindowConfig = DEFAULT_WINDOW) -> Windows:
    """Cuts windows from start to end. Windows whose share of missing rows (all
    subcarriers NaN, i.e. resampling gaps) exceeds max_gap_fraction are dropped."""
    rate = rec.meta.get("resample_hz")
    if rate is None:
        raise ValueError("recording is not resampled (meta['resample_hz'] missing)")
    n, hop = window_size(rate, cfg)
    starts = np.arange(0, len(rec) - n + 1, hop) if len(rec) >= n else np.empty(0, dtype=int)

    missing = np.isnan(rec.csi.real).all(axis=1)
    keep = [s for s in starts if missing[s:s + n].mean() <= cfg.max_gap_fraction]
    x = np.stack([rec.csi[s:s + n] for s in keep]) if keep else np.empty((0, n, rec.n_sub), np.complex64)
    return Windows(rx_id=rec.rx_id, t0=rec.t[np.array(keep, dtype=int)], x=x, rate_hz=rate)


def label_windows(t0: np.ndarray, length_s: float, segments: Sequence[Segment],
                  min_coverage: float = DEFAULT_WINDOW.min_label_coverage) -> list[str | None]:
    """Label of the segment covering most of each window, or None if no label
    covers at least min_coverage of it (e.g. a window across a state change)."""
    out: list[str | None] = []
    for a in t0:
        b = a + length_s
        cover: dict[str, float] = {}
        for s, e, lab in segments:
            ov = min(b, e) - max(a, s)
            if ov > 0:
                cover[lab] = cover.get(lab, 0.0) + ov
        best = max(cover, key=cover.get) if cover else None
        out.append(best if best is not None and cover[best] / length_s >= min_coverage else None)
    return out
