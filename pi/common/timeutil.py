"""Helpers for ESP counters that wrap around."""
from __future__ import annotations

U32 = 1 << 32


class WrapUnwrapper:
    """Turns a wrapping unsigned counter into a monotonic one.

    ESP `esp_time_us` is a u32 µs counter that wraps about every 71.6 minutes,
    and `seq` is a u32 that wraps too. Feed values in arrival order; a backward
    jump of more than half the range is treated as a wrap.
    """

    def __init__(self, modulus: int = U32):
        self.modulus = modulus
        self._last: int | None = None
        self._offset = 0

    def __call__(self, value: int) -> int:
        if self._last is not None:
            diff = value - self._last
            if diff < -self.modulus // 2:
                self._offset += self.modulus
            elif diff > self.modulus // 2:
                # late packet from before the last wrap
                return value + self._offset - self.modulus
        self._last = value
        return value + self._offset
