"""Platform adapters around ConPTY and POSIX PTYs."""

from __future__ import annotations

import os
from collections.abc import Sequence
from typing import Protocol


class PtyBackend(Protocol):
    def read(self, size: int = 4096) -> str: ...

    def write(self, text: str) -> int: ...

    def resize(self, columns: int, rows: int) -> None: ...

    def close(self) -> None: ...

    def is_alive(self) -> bool: ...


class WindowsPty:
    def __init__(
        self,
        command: Sequence[str],
        cwd: str,
        columns: int,
        rows: int,
    ) -> None:
        from winpty import PtyProcess

        environment = os.environ.copy()
        environment.setdefault("TERM", "xterm-256color")
        environment.setdefault("COLORTERM", "truecolor")
        self._process = PtyProcess.spawn(
            list(command),
            cwd=cwd,
            env=environment,
            dimensions=(rows, columns),
        )

    def read(self, size: int = 4096) -> str:
        return self._process.read(size)

    def write(self, text: str) -> int:
        return self._process.write(text)

    def resize(self, columns: int, rows: int) -> None:
        self._process.setwinsize(rows, columns)

    def close(self) -> None:
        self._process.close(force=True)

    def is_alive(self) -> bool:
        return self._process.isalive()


class PosixPty:
    def __init__(
        self,
        command: Sequence[str],
        cwd: str,
        columns: int,
        rows: int,
    ) -> None:
        from ptyprocess import PtyProcessUnicode

        environment = os.environ.copy()
        environment.setdefault("TERM", "xterm-256color")
        environment.setdefault("COLORTERM", "truecolor")
        self._process = PtyProcessUnicode.spawn(
            list(command),
            cwd=cwd,
            env=environment,
            dimensions=(rows, columns),
        )

    def read(self, size: int = 4096) -> str:
        return self._process.read(size)

    def write(self, text: str) -> int:
        return self._process.write(text)

    def resize(self, columns: int, rows: int) -> None:
        self._process.setwinsize(rows, columns)

    def close(self) -> None:
        self._process.close(force=True)

    def is_alive(self) -> bool:
        return self._process.isalive()


def default_command() -> list[str]:
    """Return an argv, not a shell command string, for the current platform."""

    if os.name == "nt":
        return [os.environ.get("COMSPEC") or "cmd.exe"]
    return [os.environ.get("SHELL") or "/bin/sh"]


def spawn_backend(
    command: Sequence[str],
    cwd: str,
    columns: int,
    rows: int,
) -> PtyBackend:
    if os.name == "nt":
        return WindowsPty(command, cwd, columns, rows)
    return PosixPty(command, cwd, columns, rows)
