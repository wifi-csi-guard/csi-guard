"""Non-blocking single-key input for the recorder (Windows console and Pi terminal)."""
from __future__ import annotations

import sys


class KeyReader:
    """`with KeyReader() as keys: k = keys.get()` -> one character or None, never blocks."""

    def __enter__(self) -> "KeyReader":
        self._posix = None
        if sys.platform != "win32" and sys.stdin.isatty():
            import termios
            import tty
            fd = sys.stdin.fileno()
            self._posix = (fd, termios.tcgetattr(fd))
            tty.setcbreak(fd)
        return self

    def __exit__(self, *exc) -> None:
        if self._posix:
            import termios
            fd, old = self._posix
            termios.tcsetattr(fd, termios.TCSADRAIN, old)

    def get(self) -> str | None:
        if sys.platform == "win32":
            import msvcrt
            if msvcrt.kbhit():
                ch = msvcrt.getwch()
                if ch in ("\x00", "\xe0"):  # arrow / function key: read and drop the second code
                    msvcrt.getwch()
                    return None
                return ch
            return None
        if not self._posix:
            return None
        import select
        if select.select([sys.stdin], [], [], 0)[0]:
            return sys.stdin.read(1)
        return None
