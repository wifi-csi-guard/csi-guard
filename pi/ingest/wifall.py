"""WiFall dataset loader (CSV -> CsiRecording).

Dataset: https://huggingface.co/datasets/RS2002/WiFall
Layout: <root>/ID<n>/<action>/<timestamp>_104_1.csv, one ~3 s action clip per file.

Notes found while testing the dataset (see Notion 06):
- `data` is [imag, real] per subcarrier. The official process1.py pairs them
  wrongly, so it is not used.
- `local_timestamp` is the ESP u32 µs counter and wraps.
- Folder names are not consistently cased (`Jump`).
"""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Iterator

import numpy as np
import pandas as pd

from pi.common.frame import CsiRecording, iq_to_complex
from pi.common.timeutil import WrapUnwrapper

# WiFall action -> our 4 states (draft, see Notion 06). WiFall has no empty room.
STATE_MAP = {
    "fall": "fall",
    "walk": "moving",
    "jump": "moving",
    "sit": "still",
    "stand": "still",
}


@dataclass
class WifallClip:
    person: str  # "ID0" .. "ID9"
    action: str  # lower-case WiFall action
    path: Path
    recording: CsiRecording

    @property
    def state(self) -> str:
        return STATE_MAP[self.action]


def _parse_csi(cell: str) -> np.ndarray:
    return np.array(cell.strip()[1:-1].split(","), dtype=np.float32)


def load_file(path: str | Path, rx_id: int = 1) -> CsiRecording:
    """Load one WiFall CSV. Rows with a CSI length that differs from the file's
    usual length are dropped, and rows whose time does not move forward are
    dropped so `t` is strictly increasing."""
    path = Path(path)
    df = pd.read_csv(path, usecols=["local_timestamp", "rssi", "first_word_invalid", "data"])
    df = df.dropna()
    raw = [_parse_csi(s) for s in df["data"]]
    lengths = np.array([r.size for r in raw])
    if lengths.size == 0:
        raise ValueError(f"{path}: no rows")
    expected = np.bincount(lengths).argmax()
    keep = lengths == expected

    unwrap = WrapUnwrapper()
    t_us = np.array([unwrap(int(v)) for v in df["local_timestamp"]], dtype=np.int64)
    csi = np.stack([
        iq_to_complex(r, bool(fwi)) for r, fwi, k in zip(raw, df["first_word_invalid"], keep) if k
    ])
    t = t_us[keep] / 1e6
    rssi = df["rssi"].to_numpy(dtype=np.float32)[keep]

    order = np.argsort(t, kind="stable")
    t, csi, rssi = t[order], csi[order], rssi[order]
    forward = np.concatenate([[True], np.diff(t) > 0])
    dropped = int((~keep).sum() + (~forward).sum())

    return CsiRecording(
        rx_id=rx_id, t=t[forward] - t[forward][0], csi=csi[forward], rssi=rssi[forward],
        meta={"source": "wifall", "file": str(path), "dropped_rows": dropped},
    )


def iter_clips(root: str | Path) -> Iterator[WifallClip]:
    """Yields every clip under the WiFall root folder (the one holding ID0..ID9)."""
    root = Path(root)
    for person_dir in sorted(p for p in root.iterdir() if p.is_dir()):
        for action_dir in sorted(p for p in person_dir.iterdir() if p.is_dir()):
            action = action_dir.name.lower()
            if action not in STATE_MAP:
                raise ValueError(f"unknown WiFall action folder: {action_dir}")
            for csv in sorted(action_dir.glob("*.csv")):
                rec = load_file(csv)
                rec.meta.update(person=person_dir.name, action=action, state=STATE_MAP[action])
                yield WifallClip(person=person_dir.name, action=action, path=csv, recording=rec)
