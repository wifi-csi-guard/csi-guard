"""Window WiFall and evaluate a model person-wise.

Run: python -m pi.eval.run_wifall --root data/raw/wifall/WiFall
The windows are cached (default data/processed/wifall_windows.npz) so later
runs skip loading the CSVs. Delete the cache after changing window settings.
"""
from __future__ import annotations

import argparse
import sys
import time
from pathlib import Path

from pi.config import DEFAULT_RESAMPLE, DEFAULT_WINDOW, WindowConfig
from pi.eval import baseline
from pi.eval.dataset import WindowSet, from_wifall
from pi.eval.evaluate import cross_validate
from pi.eval.metrics import format_report
from pi.eval.split import group_kfold, leave_one_group_out


def _cnn():
    from pi.models.deep.cnn import CnnClassifier  # needs torch: pip install -e ".[deep]"
    return CnnClassifier()


MODELS = {"baseline": baseline.NearestCentroid, "cnn": _cnn}


def load_windows(root: str, cache: Path, cfg: WindowConfig) -> WindowSet:
    if cache.exists():
        return WindowSet.load(cache)
    t = time.perf_counter()
    ws = from_wifall(root, DEFAULT_RESAMPLE, cfg)
    ws.save(cache)
    print(f"windowed {len(ws.sources)} clips in {time.perf_counter() - t:.0f}s -> {cache}", flush=True)
    return ws


def main() -> None:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser(description="Person-wise evaluation on WiFall")
    ap.add_argument("--root", default="data/raw/wifall/WiFall")
    ap.add_argument("--cache", default="data/processed/wifall_windows.npz")
    ap.add_argument("--model", choices=sorted(MODELS), default="baseline")
    ap.add_argument("--kfold", type=int, help="k person folds instead of leave-one-person-out")
    ap.add_argument("--same-person", action="store_true",
                    help="5 folds of whole clips, persons shared (comparison only, overstates accuracy)")
    ap.add_argument("--window", type=float, default=DEFAULT_WINDOW.length_s, help="window length (s)")
    ap.add_argument("--overlap", type=float, default=DEFAULT_WINDOW.overlap)
    args = ap.parse_args()

    cfg = WindowConfig(length_s=args.window, overlap=args.overlap)
    cache = Path(args.cache)
    if cfg != DEFAULT_WINDOW:
        cache = cache.with_name(f"{cache.stem}_{cfg.length_s:g}s_{cfg.overlap:g}{cache.suffix}")
    ws = load_windows(args.root, cache, cfg)
    print(f"{len(ws)} windows, {ws.n_sub} subcarriers, {ws.x.shape[1]} samples @ {ws.rate_hz:g} Hz", flush=True)
    for person, c in sorted(ws.counts().items()):
        print(f"  {person}: " + ", ".join(f"{k}={v}" for k, v in sorted(c.items())))

    groups, how = ws.person, "사람 단위"
    if args.same_person:
        groups, how = ws.clip.astype(str), "클립 단위(같은 사람 포함, 비교용)"
        splits = group_kfold(groups, 5)
    else:
        splits = group_kfold(ws.person, args.kfold) if args.kfold else leave_one_group_out(ws.person)
    t = time.perf_counter()
    res = cross_validate(ws, MODELS[args.model], splits, groups=groups)
    print()
    for f in res.folds:
        r = f.report
        if args.same_person:
            continue
        print(f"  test {f.name:>12}: n={r.n:4d}  acc={r.accuracy:.3f}  fall_recall={r.fall_recall:.3f}  false_alarm={r.false_alarm_rate:.3f}")
    print()
    print(format_report(res.total, title=f"[{args.model}] WiFall, {how} 교차검증 ({len(res.folds)} folds, {time.perf_counter() - t:.0f}s)"))


if __name__ == "__main__":
    main()
