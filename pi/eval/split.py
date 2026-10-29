"""Person-wise splits.

Windows from one person (and one clip) are strongly correlated, so a random
window split leaks the test person into training and overstates accuracy.
Every split here keeps each person entirely on one side.
"""
from __future__ import annotations

from typing import Iterator

import numpy as np

Split = tuple[str, np.ndarray, np.ndarray]  # (name, train indices, test indices)


def leave_one_group_out(groups: np.ndarray) -> Iterator[Split]:
    """One fold per person: test on that person, train on everyone else."""
    for g in sorted(set(groups.tolist())):
        test = groups == g
        yield str(g), np.flatnonzero(~test), np.flatnonzero(test)


def group_kfold(groups: np.ndarray, k: int, seed: int = 0) -> Iterator[Split]:
    """k folds of whole persons, balanced by window count (largest person first)."""
    names, sizes = np.unique(groups, return_counts=True)
    if k < 2 or k > len(names):
        raise ValueError(f"k must be between 2 and the number of persons ({len(names)})")
    order = np.random.default_rng(seed).permutation(len(names))
    order = order[np.argsort(-sizes[order], kind="stable")]
    fold_of, load = {}, np.zeros(k)
    for i in order:
        f = int(np.argmin(load))
        fold_of[names[i]] = f
        load[f] += sizes[i]
    fold = np.array([fold_of[g] for g in groups])
    for f in range(k):
        members = sorted(n for n, v in fold_of.items() if v == f)
        yield "+".join(map(str, members)), np.flatnonzero(fold != f), np.flatnonzero(fold == f)


def holdout(groups: np.ndarray, test_groups: list[str]) -> Split:
    """Fixed split, e.g. for a final test on persons never used while tuning."""
    unknown = set(test_groups) - set(groups.tolist())
    if unknown:
        raise ValueError(f"unknown persons: {sorted(unknown)}")
    test = np.isin(groups, test_groups)
    return "+".join(test_groups), np.flatnonzero(~test), np.flatnonzero(test)


def assert_no_leak(groups: np.ndarray, train: np.ndarray, test: np.ndarray) -> None:
    shared = set(groups[train].tolist()) & set(groups[test].tolist())
    if shared:
        raise AssertionError(f"persons on both sides: {sorted(shared)}")
