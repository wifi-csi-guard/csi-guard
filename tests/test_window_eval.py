import numpy as np
import pytest

from pi.common.frame import CsiRecording
from pi.config import WindowConfig
from pi.dsp.window import label_windows, make_windows, window_size
from pi.eval import baseline
from pi.eval.dataset import WindowSet, build
from pi.eval.evaluate import cross_validate
from pi.eval.metrics import format_report, report
from pi.eval.split import assert_no_leak, group_kfold, holdout, leave_one_group_out


def uniform_rec(n, n_sub=4, rate=100.0, rx_id=1, fill=None):
    csi = np.ones((n, n_sub), np.complex64) if fill is None else fill
    return CsiRecording(rx_id=rx_id, t=np.arange(n) / rate, csi=csi, rssi=np.full(n, -30, np.float32),
                        meta={"resample_hz": rate})


def test_window_size_and_count():
    assert window_size(100, WindowConfig(length_s=2.0, overlap=0.5)) == (200, 100)
    w = make_windows(uniform_rec(450), WindowConfig(length_s=2.0, overlap=0.5))
    assert w.x.shape == (3, 200, 4)
    np.testing.assert_allclose(w.t0, [0.0, 1.0, 2.0])
    assert w.length_s == pytest.approx(2.0)


def test_window_short_recording_and_gaps():
    assert len(make_windows(uniform_rec(150))) == 0
    rec = uniform_rec(300)
    rec.csi[100:130] = np.nan  # 30% of the second 1 s window
    w = make_windows(rec, WindowConfig(length_s=1.0, overlap=0.0, max_gap_fraction=0.1))
    np.testing.assert_allclose(w.t0, [0.0, 2.0])  # middle window dropped
    rec2 = uniform_rec(300)
    rec2.csi[:, 0] = np.nan  # one dead subcarrier is not a gap
    assert len(make_windows(rec2, WindowConfig(length_s=1.0, overlap=0.0))) == 3


def test_make_windows_needs_resampled_input():
    rec = uniform_rec(300)
    rec.meta.clear()
    with pytest.raises(ValueError):
        make_windows(rec)


def test_label_windows_majority_and_unclear():
    segs = [(0.0, 3.0, "still"), (3.0, 3.5, "fall"), (3.5, 10.0, "still")]
    labels = label_windows(np.array([0.0, 2.0, 2.8, 9.5]), 2.0, segs, min_coverage=0.5)
    # [2.8, 4.8): still 0.2 + 1.3 = 1.5 s -> still; [9.5, 11.5): only 0.5 s covered
    assert labels == ["still", "still", "still", None]
    assert label_windows(np.array([2.5]), 1.0, [(0, 3, "a"), (3, 4, "b")], 0.6) == [None]


def test_build_rejects_mixed_subcarrier_counts():
    items = [
        (uniform_rec(300, n_sub=52), [(0, 3, "fall")], "A", "a"),
        (uniform_rec(300, n_sub=245), [(0, 3, "fall")], "B", "b"),
    ]
    with pytest.raises(ValueError, match="subcarriers"):
        build(items)


def test_splits_keep_persons_apart():
    groups = np.array(["A"] * 50 + ["B"] * 10 + ["C"] * 10 + ["D"] * 30)
    folds = list(leave_one_group_out(groups))
    assert [f[0] for f in folds] == ["A", "B", "C", "D"]
    seen = np.concatenate([f[2] for f in folds])
    assert sorted(seen) == list(range(len(groups)))
    for k in (2, 3):
        kf = list(group_kfold(groups, k))
        assert len(kf) == k and sorted(np.concatenate([f[2] for f in kf])) == list(range(len(groups)))
        for _, tr, te in kf:
            assert_no_leak(groups, tr, te)
    name, tr, te = holdout(groups, ["B", "C"])
    assert name == "B+C" and len(te) == 20
    with pytest.raises(AssertionError):
        assert_no_leak(groups, np.array([0, 55]), np.array([1]))


def test_metrics():
    y = ["fall", "fall", "fall", "fall", "still", "still", "moving", "moving", "moving", "moving"]
    p = ["fall", "fall", "fall", "still", "fall", "still", "moving", "moving", "fall", "moving"]
    r = report(y, p)
    assert r.accuracy == pytest.approx(0.7)
    assert r.fall_recall == pytest.approx(0.75)
    assert r.false_alarm_rate == pytest.approx(2 / 6)
    assert np.isnan(r.recall("empty"))  # no empty-room windows (like WiFall)
    text = format_report(r)
    assert "70.0%" in text and "empty" not in text
    assert (r + r).n == 20
    with pytest.raises(ValueError):
        report(["walk"], ["fall"])


def _synthetic_set(rng, persons=("A", "B", "C", "D")):
    """'moving' windows have a strong slow oscillation, 'still' are flat noise."""
    t = np.arange(200) / 100
    items = []
    for p in persons:
        for i, lab in enumerate(["moving", "still", "fall"] * 4):
            amp = 20 + rng.normal(0, 0.3, (200, 8))
            if lab == "moving":
                amp += 6 * np.sin(2 * np.pi * 1.0 * t)[:, None]
            if lab == "fall":
                amp += np.where(t > 1.0, 8.0, 0.0)[:, None]
            items.append((uniform_rec(200, n_sub=8, fill=amp.astype(np.complex64)), [(0, 2, lab)], p, f"{p}{i}"))
    return build(items)


def test_cross_validate_end_to_end(tmp_path):
    ws = _synthetic_set(np.random.default_rng(0))
    assert len(ws) == 48 and ws.n_sub == 8
    res = cross_validate(ws, baseline.NearestCentroid, leave_one_group_out(ws.person))
    assert [f.name for f in res.folds] == ["A", "B", "C", "D"]
    assert res.total.n == 48 and res.total.accuracy > 0.9

    path = tmp_path / "w.npz"
    ws.save(path)
    back = WindowSet.load(path)
    np.testing.assert_array_equal(back.x, ws.x)
    assert back.sources == ws.sources and back.counts() == ws.counts()
