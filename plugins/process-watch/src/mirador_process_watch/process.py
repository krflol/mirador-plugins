"""Cross-platform, non-PTY process-tree lifecycle."""

from __future__ import annotations

import locale
import os
import signal
import subprocess
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import TextIO, cast


class ProcessTree:
    """One direct-argv child whose descendants are stopped as a unit."""

    def __init__(self, process: subprocess.Popen[str]) -> None:
        self.process = process

    @classmethod
    def start(
        cls,
        command: Sequence[str],
        cwd: str,
        environment: Mapping[str, str],
    ) -> ProcessTree:
        if os.name == "nt":
            process = subprocess.Popen(
                list(command),
                cwd=cwd,
                env=dict(environment),
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                encoding=locale.getpreferredencoding(False),
                errors="replace",
                bufsize=1,
                creationflags=getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
                | getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
        else:
            process = subprocess.Popen(
                list(command),
                cwd=cwd,
                env=dict(environment),
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                encoding=locale.getpreferredencoding(False),
                errors="replace",
                bufsize=1,
                start_new_session=True,
            )
        return cls(process)

    @property
    def output(self) -> TextIO:
        stream = self.process.stdout
        if stream is None:  # construction above makes this an invariant
            raise RuntimeError("process output pipe is unavailable")
        return cast(TextIO, stream)

    def wait(self) -> int:
        return self.process.wait()

    def running(self) -> bool:
        return self.process.poll() is None

    def stop(self, *, force: bool = False) -> None:
        if os.name == "nt":
            if not self.running():
                return
            self._stop_windows(force=force)
        else:
            # A POSIX process group can still contain descendants after its
            # leader exits, so the leader's status is not enough to skip this.
            self._stop_posix(force=force)

    def _stop_windows(self, *, force: bool) -> None:
        system_root = os.environ.get("SystemRoot", r"C:\Windows")
        taskkill = str(Path(system_root) / "System32" / "taskkill.exe")
        # Without /F, taskkill may let descendants survive once the direct
        # parent acknowledges termination. A command watcher must not turn a
        # cancelled build into detached compilers, so Windows always stops the
        # recorded tree as one forceful operation.
        command = [taskkill, "/PID", str(self.process.pid), "/T", "/F"]
        subprocess.run(
            command,
            check=False,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        try:
            self.process.wait(timeout=1)
        except subprocess.TimeoutExpired:
            self.process.kill()

    def _stop_posix(self, *, force: bool) -> None:
        # These names are absent from Windows type stubs even though this
        # branch only runs on POSIX. Runtime lookup keeps one typed source tree.
        selected = getattr(signal, "SIGKILL") if force else signal.SIGTERM  # noqa: B009
        kill_group = getattr(os, "killpg")  # noqa: B009
        try:
            kill_group(self.process.pid, selected)
        except ProcessLookupError:
            return
        if not force:
            try:
                self.process.wait(timeout=1)
            except subprocess.TimeoutExpired:
                pass
            # The group can outlive its leader when a descendant ignores
            # SIGTERM. Always follow the grace period with SIGKILL; if every
            # member exited already, the group simply no longer exists.
            self._stop_posix(force=True)
