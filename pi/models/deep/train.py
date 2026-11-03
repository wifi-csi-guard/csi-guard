"""Train the CNN on every WiFall window and save it for live use.

Run: python -m pi.models.deep.train --out data/models/cnn_wifall.pt
Uses the window cache from pi.eval.run_wifall (built on first use).
Model files are not committed (*.pt is in .gitignore).
"""
from __future__ import annotations

import argparse
import time
from pathlib import Path

from pi.config import DEFAULT_WINDOW
from pi.eval.run_wifall import load_windows
from pi.models.deep.cnn import CnnClassifier


def main() -> None:
    ap = argparse.ArgumentParser(description="Train the CNN on all WiFall windows")
    ap.add_argument("--root", default="data/raw/wifall/WiFall")
    ap.add_argument("--cache", default="data/processed/wifall_windows.npz")
    ap.add_argument("--out", default="data/models/cnn_wifall.pt")
    args = ap.parse_args()

    ws = load_windows(args.root, Path(args.cache), DEFAULT_WINDOW)
    t = time.perf_counter()
    model = CnnClassifier().fit(ws.x, ws.y)
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    model.save(out)
    print(f"trained on {len(ws)} windows in {time.perf_counter() - t:.0f}s, "
          f"final loss {model.history[-1]:.3f}, classes {[str(c) for c in model.classes]} -> {out}")


if __name__ == "__main__":
    main()
