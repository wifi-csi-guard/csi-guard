"""Cross-validation shared by both models.

A model only needs `fit(x, y)` and `predict(x)`, where x is the window array
of a WindowSet (complex64, (n, n_samples, n_sub)). Feature extraction belongs
inside the model, so the feature-based and the deep model are evaluated the
same way on the same splits.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Callable, Iterable, Protocol

import numpy as np

from pi.config import LABELS
from pi.eval.dataset import WindowSet
from pi.eval.metrics import Report, report
from pi.eval.split import Split, assert_no_leak


class Classifier(Protocol):
    def fit(self, x: np.ndarray, y: np.ndarray) -> "Classifier": ...

    def predict(self, x: np.ndarray) -> np.ndarray: ...


@dataclass
class FoldResult:
    name: str  # test person(s)
    n_train: int
    report: Report


@dataclass
class CvResult:
    folds: list[FoldResult]

    @property
    def total(self) -> Report:
        """All test windows pooled (each window is tested exactly once)."""
        out = self.folds[0].report
        for f in self.folds[1:]:
            out = out + f.report
        return out


def cross_validate(ws: WindowSet, make_model: Callable[[], Classifier], splits: Iterable[Split],
                   labels=LABELS, groups: np.ndarray | None = None) -> CvResult:
    """Trains a fresh model per fold and tests it on the held-out persons.

    `groups` is what must not appear on both sides (default: person). Pass
    clip ids only for a deliberate same-person comparison.
    """
    groups = ws.person if groups is None else groups
    folds = []
    for name, train, test in splits:
        assert_no_leak(groups, train, test)
        model = make_model().fit(ws.x[train], ws.y[train])
        pred = model.predict(ws.x[test])
        folds.append(FoldResult(name, len(train), report(ws.y[test], pred, labels)))
    if not folds:
        raise ValueError("no folds")
    return CvResult(folds)
