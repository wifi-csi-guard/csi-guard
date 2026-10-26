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
