import numpy as np
import pytest

torch = pytest.importorskip("torch")

from pi.models.deep.cnn import CnnClassifier, CnnConfig, preprocess


def _windows(rng, n_per, n_sub, t=100):
    """'moving' = slow oscillation on all subcarriers, 'still' = flat noise."""
    tt = np.arange(t) / 50
    x, y = [], []
    for lab in ("moving", "still"):
        for _ in range(n_per):
            amp = 20 + rng.normal(0, 0.3, (t, n_sub))
            if lab == "moving":
                amp += 6 * np.sin(2 * np.pi * (0.8 + rng.random()) * tt + rng.random() * 6)[:, None]
            x.append(amp.astype(np.complex64))
            y.append(lab)
    return np.stack(x), np.array(y)


def test_preprocess_shape_and_nan():
    x = np.ones((2, 10, 3), np.complex64)
    x[:, :, 0] = np.nan  # dead subcarrier
    p = preprocess(x, time_pool=4)
    assert p.shape == (2, 1, 2, 3) and np.isfinite(p).all()


def test_cnn_learns_and_ignores_subcarrier_count():
    rng = np.random.default_rng(0)
    x, y = _windows(rng, 24, n_sub=8)
    # small batches: with one batch per epoch BatchNorm running stats never settle
    model = CnnClassifier(CnnConfig(epochs=15, batch_size=16, channels=(8, 8), time_pool=2)).fit(x, y)
    assert model.history[-1] < model.history[0]
    x2, y2 = _windows(rng, 10, n_sub=13)  # different subcarrier count, same model
    assert (model.predict(x2) == y2).mean() > 0.9
    proba = model.predict_proba(x2)
    assert proba.shape == (20, 2) and np.allclose(proba.sum(axis=1), 1, atol=1e-5)
