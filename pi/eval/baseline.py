"""Sanity-check baseline: nearest centroid on a few amplitude statistics.

Not one of the project models. It only shows that the windowing and the
evaluation run end to end and gives a floor that real models must beat.
Features are averaged over subcarriers, so any subcarrier count works.
"""
from __future__ import annotations

import warnings

import numpy as np


SMOOTH = 10  # samples; raw amplitude is dominated by sample-to-sample noise


def amplitude_features(x: np.ndarray) -> np.ndarray:
    """(n, n_samples, n_sub) complex -> (n, 5) float."""
    amp = np.abs(x).astype(np.float32)
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", RuntimeWarning)  # all-NaN subcarriers (DC, invalid first word)
        level = np.nanmean(amp, axis=(1, 2))
        rel = np.nan_to_num(amp / level[:, None, None])  # AGC keeps the absolute level meaningless
        c = np.cumsum(rel, axis=1)
        smooth = (c[:, SMOOTH:] - c[:, :-SMOOTH]) / SMOOTH  # moving average over time
        std_t = smooth.std(axis=1)  # (n, n_sub): how much each subcarrier moves
        band = np.nanmean(amp, axis=2)  # (n, n_samples)
        feats = np.stack([
            std_t.mean(axis=1),
            std_t.max(axis=1),
            np.abs(np.diff(smooth, axis=1)).mean(axis=(1, 2)),  # how fast
            np.nanstd(band, axis=1),  # whole-band level change
            level,
        ], axis=1)
    return np.nan_to_num(feats)


class NearestCentroid:
    def fit(self, x: np.ndarray, y: np.ndarray) -> "NearestCentroid":
        f = amplitude_features(x)
        self.mu, self.sd = f.mean(axis=0), f.std(axis=0) + 1e-9
        z = (f - self.mu) / self.sd
        self.classes = np.unique(y)
        self.centroids = np.stack([z[y == c].mean(axis=0) for c in self.classes])
        return self

    def predict(self, x: np.ndarray) -> np.ndarray:
        z = (amplitude_features(x) - self.mu) / self.sd
        d = ((z[:, None, :] - self.centroids[None]) ** 2).sum(axis=2)
        return self.classes[d.argmin(axis=1)]
