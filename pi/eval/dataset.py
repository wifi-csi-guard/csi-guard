"""Labeled windows from many recordings, ready for training and evaluation.

`WindowSet` is what both models train on: x (windows), y (state label),
person (for person-wise splits) and clip (which recording a window came from).
"""
from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Iterable, Sequence

import numpy as np

from pi.common.frame import CsiRecording
from pi.config import DEFAULT_RESAMPLE, DEFAULT_WINDOW, ResampleConfig, WindowConfig
from pi.dsp.resample import resample
from pi.dsp.window import Segment, label_windows, make_windows


@dataclass
class WindowSet:
    x: np.ndarray  # complex64, shape (n, n_samples, n_sub)
    y: np.ndarray  # str, shape (n,)
    person: np.ndarray  # str, shape (n,)
    clip: np.ndarray  # int, shape (n,), index into `sources`
    rate_hz: float
    sources: list[str] = field(default_factory=list)  # e.g. file path per clip

    def __len__(self) -> int:
        return self.y.shape[0]

    @property
    def n_sub(self) -> int:
        return self.x.shape[2]

    def subset(self, idx: np.ndarray) -> "WindowSet":
        return WindowSet(self.x[idx], self.y[idx], self.person[idx], self.clip[idx], self.rate_hz, self.sources)

    def counts(self) -> dict[str, dict[str, int]]:
        """person -> label -> number of windows."""
        out: dict[str, dict[str, int]] = {}
        for p, lab in zip(self.person, self.y):
            out.setdefault(str(p), {}).setdefault(str(lab), 0)
            out[str(p)][str(lab)] += 1
        return out

    def save(self, path: str | Path) -> None:
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        np.savez_compressed(path, x=self.x, y=self.y, person=self.person, clip=self.clip,
                            rate_hz=self.rate_hz, sources=np.array(self.sources))

    @classmethod
    def load(cls, path: str | Path) -> "WindowSet":
        d = np.load(path, allow_pickle=False)
        return cls(d["x"], d["y"], d["person"], d["clip"], float(d["rate_hz"]), d["sources"].tolist())


def build(items: Iterable[tuple[CsiRecording, Sequence[Segment], str, str]],
          resample_cfg: ResampleConfig = DEFAULT_RESAMPLE,
          window_cfg: WindowConfig = DEFAULT_WINDOW) -> WindowSet:
    """items: (raw recording, label segments, person, source name).

    Windows without a clear label are skipped. All recordings must have the
    same subcarrier count; mixing WiFall (52) and ESP32-C5 HE20 (245) needs a
    decision on the model input first, so it is an error here.
    """
    xs, ys, persons, clips, sources = [], [], [], [], []
    rate = resample_cfg.rate_hz
    for rec, segments, person, source in items:
        r = resample(rec, resample_cfg)
        w = make_windows(r, window_cfg)
        labels = label_windows(w.t0, w.length_s, segments, window_cfg.min_label_coverage)
        keep = [i for i, lab in enumerate(labels) if lab is not None]
        if not keep:
            continue
        if xs and w.x.shape[2] != xs[0].shape[2]:
            raise ValueError(f"{source}: {w.x.shape[2]} subcarriers, earlier recordings have {xs[0].shape[2]}")
        xs.append(w.x[keep])
        ys += [labels[i] for i in keep]
        persons += [person] * len(keep)
        clips += [len(sources)] * len(keep)
        sources.append(source)
    if not xs:
        raise ValueError("no labeled windows")
    return WindowSet(np.concatenate(xs), np.array(ys), np.array(persons), np.array(clips), rate, sources)


def from_wifall(root: str | Path, resample_cfg: ResampleConfig = DEFAULT_RESAMPLE,
                window_cfg: WindowConfig = DEFAULT_WINDOW) -> WindowSet:
    """Every WiFall clip, labeled with its state over the whole clip."""
    from pi.ingest import wifall

    def items():
        for clip in wifall.iter_clips(root):
            rec = clip.recording
            yield rec, [(rec.t[0], rec.t[-1], clip.state)], clip.person, str(clip.path)

    return build(items(), resample_cfg, window_cfg)
