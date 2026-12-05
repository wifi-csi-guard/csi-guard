import json
import pickle

import numpy as np

from pi.models.feature import fall_event as fe
from pi.models.feature import learn

RNG = np.random.default_rng(1)


def fake_session(sid, n_falls=3, n_other=12, separable=True):
    out = []
    for k in range(n_falls + n_other):
        fall = k < n_falls
        x = RNG.normal(3.0 if fall and separable else 0.0, 0.5, len(fe.FEATURE_NAMES))
        out.append(fe.Event(k, k + 1, x, "fall" if fall else "moving", f"{sid}/r{k % 2}"))
    return out


def setup(tmp_path, monkeypatch, separable=True):
    root = tmp_path / "sessions"
    for sid in ("S1", "S2", "S3", "S4"):
        (root / sid).mkdir(parents=True)
        (root / sid / "meta.json").write_text("{}")
    data = {sid: fake_session(sid, separable=separable) for sid in ("S1", "S2", "S3", "S4")}
    monkeypatch.setattr(fe, "session_events", lambda p: data[p.name])
    return root, dict(feedback=tmp_path / "det.jsonl", model_path=tmp_path / "m.pkl",
                      history=tmp_path / "hist", cache=tmp_path / "cache", log=lambda s: None)


def test_good_data_is_deployed_and_feedback_counts(tmp_path, monkeypatch):
    root, paths = setup(tmp_path, monkeypatch)
    x = RNG.normal(0, 0.5, len(fe.FEATURE_NAMES)).tolist()
    lines = [{"id": 1, "wall": "w1", "action": "false_alarm", "x": x},
             {"id": 2, "wall": "w2", "action": "confirmed", "x": x},
             {"id": 2, "wall": "w2", "action": None}]  # answer withdrawn: not used
    paths["feedback"].write_text("\n".join(json.dumps(r) for r in lines))
    rec, model = learn.learn(root, **paths)
    assert rec["unit"] == "session" and rec["sessions"] == ["S1", "S2", "S3", "S4"]
    assert rec["feedback"] == 1 and rec["events"] == 4 * 15 + 1
    assert rec["cv"]["recall"] >= 0.8 and rec["cv"]["false_alarm"] <= 0.2 and rec["deployed"]
    assert [c["train_units"] for c in rec["curve"]] == [1, 2, 3]  # accuracy vs. amount of data
    with open(paths["model_path"], "rb") as fh:
        assert pickle.load(fh).threshold == learn.THRESHOLD
    assert len(learn.read_history(paths["history"])) == 1
    assert (paths["cache"] / "S1.pkl").exists()


def test_bad_run_keeps_the_deployed_model(tmp_path, monkeypatch):
    root, paths = setup(tmp_path, monkeypatch, separable=False)  # labels unrelated to the features
    rec, _ = learn.learn(root, **paths)
    assert not rec["passed"] and not rec["deployed"] and not paths["model_path"].exists()
    assert (paths["history"] / f"fall_event-{rec['version']}.pkl").exists()  # kept for inspection anyway


def test_learn_skips_excluded_bands_and_stale_feedback(tmp_path, monkeypatch):
    root, paths = setup(tmp_path, monkeypatch)
    (root / "S4" / "meta.json").write_text(json.dumps({"band": "2.4g"}))
    paths["feedback"].write_text(json.dumps({"wall": 1, "id": 1, "action": "confirmed", "x": [0.0] * 9}) + "\n")
    rec, _ = learn.learn(root, deploy=False, **paths)
    assert "S4" not in rec["sessions"] and any(s.startswith("S4:") for s in rec["skipped"])
    assert rec["feedback"] == 0  # features from before the feature set changed
