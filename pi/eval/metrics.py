"""Metrics checked against the deck targets.

- accuracy: share of windows with the right state
- fall recall: share of fall windows predicted as fall
- false alarm rate: share of non-fall windows predicted as fall
  (deck: "일상 동작 오탐률")
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Sequence

import numpy as np

from pi.config import DEFAULT_TARGETS, LABELS, EvalTargets

FALL = "fall"


def confusion(y_true: Sequence[str], y_pred: Sequence[str], labels: Sequence[str] = LABELS) -> np.ndarray:
    """Rows = true label, columns = predicted label, in `labels` order."""
    index = {lab: i for i, lab in enumerate(labels)}
    cm = np.zeros((len(labels), len(labels)), dtype=np.int64)
    for t, p in zip(y_true, y_pred):
        if t not in index or p not in index:
            raise ValueError(f"label not in {list(labels)}: {t if t not in index else p}")
        cm[index[t], index[p]] += 1
    return cm


def _ratio(a: float, b: float) -> float:
    return float(a / b) if b else float("nan")


@dataclass
class Report:
    labels: tuple[str, ...]
    cm: np.ndarray

    @property
    def n(self) -> int:
        return int(self.cm.sum())

    @property
    def accuracy(self) -> float:
        return _ratio(np.trace(self.cm), self.cm.sum())

    def recall(self, label: str) -> float:
        i = self.labels.index(label)
        return _ratio(self.cm[i, i], self.cm[i].sum())

    def precision(self, label: str) -> float:
        i = self.labels.index(label)
        return _ratio(self.cm[i, i], self.cm[:, i].sum())

    @property
    def fall_recall(self) -> float:
        return self.recall(FALL)

    @property
    def false_alarm_rate(self) -> float:
        f = self.labels.index(FALL)
        others = [i for i in range(len(self.labels)) if i != f]
        return _ratio(self.cm[others, f].sum(), self.cm[others].sum())

    def __add__(self, other: "Report") -> "Report":
        if self.labels != other.labels:
            raise ValueError("label order differs")
        return Report(self.labels, self.cm + other.cm)


def report(y_true: Sequence[str], y_pred: Sequence[str], labels: Sequence[str] = LABELS) -> Report:
    return Report(tuple(labels), confusion(y_true, y_pred, labels))


def format_report(r: Report, targets: EvalTargets = DEFAULT_TARGETS, title: str = "") -> str:
    def pct(v: float) -> str:
        return "  -  " if np.isnan(v) else f"{v * 100:5.1f}%"

    def mark(ok: bool | None) -> str:
        return "" if ok is None else ("  OK" if ok else "  미달")

    def check(v: float, target: float, higher: bool) -> bool | None:
        return None if np.isnan(v) else (v >= target if higher else v <= target)

    present = [i for i in range(len(r.labels)) if r.cm[i].sum() or r.cm[:, i].sum()]
    names = [r.labels[i] for i in present]
    w = max(6, *(len(s) for s in names))
    lines = [title] if title else []
    lines.append(f"windows {r.n}")
    lines.append(f"정확도        {pct(r.accuracy)}  (목표 {targets.accuracy * 100:.0f}% 이상){mark(check(r.accuracy, targets.accuracy, True))}")
    lines.append(f"낙상 탐지율   {pct(r.fall_recall)}  (목표 {targets.fall_recall * 100:.0f}% 이상){mark(check(r.fall_recall, targets.fall_recall, True))}")
    lines.append(f"오탐률        {pct(r.false_alarm_rate)}  (목표 {targets.false_alarm_rate * 100:.0f}% 이하){mark(check(r.false_alarm_rate, targets.false_alarm_rate, False))}")
    lines.append("")
    lines.append("실제\\예측 ".ljust(w + 2) + "".join(s.rjust(w + 1) for s in names) + "   재현율  정밀도")
    for i in present:
        row = "".join(str(r.cm[i, j]).rjust(w + 1) for j in present)
        lab = r.labels[i]
        lines.append(lab.ljust(w + 2) + row + f"  {pct(r.recall(lab))}  {pct(r.precision(lab))}")
    return "\n".join(lines)
