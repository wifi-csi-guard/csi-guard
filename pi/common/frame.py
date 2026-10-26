"""Standard in-memory CSI format.

Every source (WiFall CSV, simulator, real ESP) is converted to CsiFrame by a
loader. Code after the loader must only use CsiFrame, never source-specific
fields, so a new source only needs a new loader.
"""
from __future__ import annotations

from dataclasses import dataclass, field

import numpy as np


@dataclass
class CsiFrame:
    rx_id: int
    t: float  # seconds on a single monotonic timeline (wrap-corrected)
    csi: np.ndarray  # complex64, shape (n_sub,); NaN where a subcarrier is invalid
    rssi: float
    seq: int | None = None
    rate_mode: int | None = None
    channel: int | None = None
    bandwidth_mhz: int | None = None
    meta: dict = field(default_factory=dict)  # source-specific extras, for debugging only

    @property
    def n_sub(self) -> int:
        return self.csi.shape[0]

    @property
    def amplitude(self) -> np.ndarray:
        return np.abs(self.csi)


@dataclass
class CsiRecording:
    """A run of CsiFrames from one receiver, stored as arrays for batch work."""

    rx_id: int
    t: np.ndarray  # float64, shape (n,), seconds, strictly increasing
    csi: np.ndarray  # complex64, shape (n, n_sub)
    rssi: np.ndarray  # float32, shape (n,)
    meta: dict = field(default_factory=dict)  # e.g. label, person, source file

    def __post_init__(self):
        n = self.t.shape[0]
        if self.csi.ndim != 2 or self.csi.shape[0] != n or self.rssi.shape != (n,):
            raise ValueError(f"shape mismatch: t {self.t.shape}, csi {self.csi.shape}, rssi {self.rssi.shape}")

    def __len__(self) -> int:
        return self.t.shape[0]

    @property
    def n_sub(self) -> int:
        return self.csi.shape[1]

    @property
    def duration(self) -> float:
        return float(self.t[-1] - self.t[0]) if len(self) else 0.0

    @classmethod
    def from_frames(cls, frames: list[CsiFrame], meta: dict | None = None) -> "CsiRecording":
        if not frames:
            raise ValueError("no frames")
        rx = {f.rx_id for f in frames}
        if len(rx) != 1:
            raise ValueError(f"frames from several receivers: {sorted(rx)}")
        return cls(
            rx_id=frames[0].rx_id,
            t=np.array([f.t for f in frames], dtype=np.float64),
            csi=np.stack([f.csi for f in frames]).astype(np.complex64),
            rssi=np.array([f.rssi for f in frames], dtype=np.float32),
            meta=dict(meta or {}),
        )


def iq_to_complex(values, first_word_invalid: bool = False) -> np.ndarray:
    """ESP raw CSI ([imag, real] per subcarrier) -> complex64 array.

    If first_word_invalid, the first 4 bytes (2 subcarriers) are set to NaN.
    """
    arr = np.asarray(values, dtype=np.float32)
    if arr.ndim != 1 or arr.size % 2:
        raise ValueError("expected a flat list of [imag, real] pairs")
    out = (arr[1::2] + 1j * arr[0::2]).astype(np.complex64)
    if first_word_invalid:
        out[:2] = np.nan
    return out
