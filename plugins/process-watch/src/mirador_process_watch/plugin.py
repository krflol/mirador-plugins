"""A bounded, non-interactive command observer."""

from __future__ import annotations

import os
import re
import shlex
import subprocess
import threading
import time
import unicodedata
from collections import deque
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from mirador_plugin_sdk import Binding, Frame, InputPolicy, KeyEvent, Line, MouseEvent, Plugin, Span

from .process import ProcessTree

MAX_LINE_CHARACTERS = 4_096
ANSI = re.compile(r"\x1b(?:\[[0-?]*[ -/]*[@-~]|\][^\x07]*(?:\x07|\x1b\\))")


class ProcessWatchPlugin(Plugin):
    title = "Process"
    refresh_ms = 250

    def __init__(self) -> None:
        super().__init__()
        self._lock = threading.RLock()
        self._stop = threading.Event()
        self._dirty = threading.Event()
        self._process: ProcessTree | None = None
        self._generation = 0
        self._cancel_requested = False
        self._phase = "idle"
        self._command: list[str] = []
        self._cwd = ""
        self._environment: dict[str, str] = {}
        self._name = "Process"
        self._autostart = False
        self._retained = 500
        self._lines: deque[str] = deque(maxlen=self._retained)
        self._columns = 80
        self._rows = 24
        self._scroll = 0
        self._started_at: float | None = None
        self._finished_at: float | None = None
        self._exit_code: int | None = None
        self._error: str | None = None
        self._publisher: threading.Thread | None = None

    def on_start(self, config: Mapping[str, Any], cwd: str) -> None:
        self._command = _command(config.get("command"))
        self._cwd = _cwd(config.get("cwd"), cwd)
        self._name = _name(config.get("name"), self._command[0])
        self._autostart = _boolean(config.get("autostart", False), "autostart")
        self._retained = _integer(config.get("output_lines", 500), "output_lines", 10, 10_000)
        self._environment = _environment(config.get("environment"))
        self._lines = deque(maxlen=self._retained)
        self._publisher = threading.Thread(
            target=self._publish_loop,
            name="mirador-process-watch-render",
            daemon=True,
        )
        self._publisher.start()
        if self._autostart:
            self._start_process()
        else:
            self._request_frame()

    def on_resize(self, columns: int, rows: int) -> None:
        with self._lock:
            self._columns, self._rows = columns, rows
            self._clamp_scroll()
        self._request_frame()

    def on_key(self, event: KeyEvent) -> None:
        if event.key == "r":
            self._start_process()
            return
        if event.key == "x":
            self._request_stop()
            return

        amount = max(1, self._rows - 5)
        with self._lock:
            if event.key in {"Up", "k"}:
                self._scroll += 1
            elif event.key in {"Down", "j"}:
                self._scroll = max(0, self._scroll - 1)
            elif event.key == "PageUp":
                self._scroll += amount
            elif event.key == "PageDown":
                self._scroll = max(0, self._scroll - amount)
            elif event.key in {"Home", "g"}:
                self._scroll = len(self._lines)
            elif event.key in {"End", "G"}:
                self._scroll = 0
            else:
                return
            self._clamp_scroll()
        self._request_frame()

    def on_mouse(self, event: MouseEvent) -> None:
        if event.kind not in {"scroll_up", "scroll_down"}:
            return
        with self._lock:
            self._scroll += 1 if event.kind == "scroll_up" else -1
            self._clamp_scroll()
        self._request_frame()

    def on_tick(self) -> None:
        with self._lock:
            running = self._phase in {"starting", "running", "stopping"}
        if running:
            self._request_frame()

    def on_shutdown(self) -> None:
        self._stop.set()
        self._dirty.set()
        with self._lock:
            process = self._process
            self._cancel_requested = True
        if process is not None:
            process.stop(force=True)

    def _start_process(self) -> None:
        with self._lock:
            if self._phase in {"starting", "running", "stopping"}:
                return
            self._generation += 1
            generation = self._generation
            self._cancel_requested = False
            self._phase = "starting"
            self._lines.clear()
            self._scroll = 0
            self._started_at = time.monotonic()
            self._finished_at = None
            self._exit_code = None
            self._error = None
        threading.Thread(
            target=self._run_process,
            args=(generation,),
            name="mirador-process-watch-child",
            daemon=True,
        ).start()
        self._request_frame()

    def _request_stop(self) -> None:
        with self._lock:
            if self._phase not in {"starting", "running"}:
                return
            self._phase = "stopping"
            self._cancel_requested = True
            process = self._process
        if process is not None:
            threading.Thread(
                target=process.stop,
                name="mirador-process-watch-stop",
                daemon=True,
            ).start()
        self._request_frame()

    def _run_process(self, generation: int) -> None:
        environment = os.environ.copy()
        environment.update(self._environment)
        try:
            process = ProcessTree.start(self._command, self._cwd, environment)
        except Exception as error:
            self._finish_start_error(generation, error)
            return

        with self._lock:
            if generation != self._generation or self._stop.is_set():
                process.stop(force=True)
                process.output.close()
                return
            self._process = process
            cancelled = self._cancel_requested
            if not cancelled:
                self._phase = "running"
        self._request_frame()
        if cancelled:
            process.stop()

        try:
            output = process.output
            try:
                while raw := output.readline(MAX_LINE_CHARACTERS + 1):
                    self._append_output(raw)
                code = process.wait()
            finally:
                output.close()
        except Exception as error:
            self._finish_read_error(generation, process, error)
            return

        with self._lock:
            if generation != self._generation:
                return
            cancelled = self._cancel_requested
            self._process = None
            self._finished_at = time.monotonic()
            self._exit_code = code
            self._phase = "stopped" if cancelled else "finished"
        if not cancelled and not self._stop.is_set():
            self.watch(_outcome(self._name, code, self._elapsed()))
        self._request_frame()

    def _finish_start_error(self, generation: int, error: Exception) -> None:
        with self._lock:
            if generation != self._generation:
                return
            cancelled = self._cancel_requested
            self._finished_at = time.monotonic()
            self._error = None if cancelled else f"could not start: {error}"
            self._phase = "stopped" if cancelled else "failed"
        if not cancelled and not self._stop.is_set():
            self.watch(_watch_line(f"{self._name} could not start: {error}"))
        self._request_frame()

    def _finish_read_error(
        self,
        generation: int,
        process: ProcessTree,
        error: Exception,
    ) -> None:
        process.stop(force=True)
        with self._lock:
            if generation != self._generation:
                return
            cancelled = self._cancel_requested
            self._process = None
            self._finished_at = time.monotonic()
            self._error = None if cancelled else f"could not read output: {error}"
            self._phase = "stopped" if cancelled else "failed"
        if not cancelled and not self._stop.is_set():
            self.watch(f"{self._name} failed while reading its output")
        self._request_frame()

    def _append_output(self, raw: str) -> None:
        clean = _clean_line(raw)
        with self._lock:
            if self._scroll > 0:
                self._scroll += 1
            self._lines.append(clean)
            self._clamp_scroll()
        self._request_frame()

    def _clamp_scroll(self) -> None:
        viewport = max(1, self._rows - 5)
        self._scroll = min(max(0, self._scroll), max(0, len(self._lines) - viewport))

    def _request_frame(self) -> None:
        self._dirty.set()

    def _publish_loop(self) -> None:
        last = 0.0
        while not self._stop.is_set():
            if not self._dirty.wait(0.25):
                continue
            self._dirty.clear()
            if self._stop.is_set():
                return
            remaining = 0.05 - (time.monotonic() - last)
            if remaining > 0:
                self._stop.wait(remaining)
            if self._stop.is_set():
                return
            self.publish(self._snapshot())
            last = time.monotonic()

    def _snapshot(self) -> Frame:
        with self._lock:
            phase = self._phase
            elapsed = self._elapsed()
            error = self._error
            code = self._exit_code
            available = list(self._lines)
            viewport = max(1, self._rows - 5)
            end = len(available) - self._scroll
            start = max(0, end - viewport)
            output = available[start:end]
            scroll = self._scroll

        status, colour = _status(phase, code, error, elapsed)
        command = _display_command(self._command)
        lines = [
            Line.from_spans(
                Span(status, fg=colour, bold=True),
                Span(f"  {command}", fg="theme:muted"),
            ),
            Line.text(self._cwd, fg="theme:muted"),
            Line.text(""),
        ]
        if output:
            lines.extend(Line.text(line) for line in output)
        else:
            lines.append(Line.text("No output yet.", fg="theme:muted"))

        keys = ["Up", "Down", "k", "j", "PageUp", "PageDown", "Home", "End", "g", "G"]
        bindings = [
            Binding("↑ / ↓", "scroll"),
            Binding("PgUp / PgDn", "page"),
        ]
        if phase in {"starting", "running"}:
            keys.append("x")
            bindings.insert(0, Binding("x", "stop", True))
        elif phase != "stopping":
            keys.append("r")
            bindings.insert(0, Binding("r", "run", True))
        counter = (
            f"{phase} {_duration(elapsed)}"
            if phase in {"starting", "running", "stopping"}
            else phase
        )
        if scroll:
            counter = f"{counter} · -{scroll}"
        return Frame(
            title=self._name,
            counter=counter,
            lines=tuple(lines),
            bindings=tuple(bindings),
            input=InputPolicy(keys=tuple(keys), mouse=True),
        )

    def _elapsed(self) -> float:
        if self._started_at is None:
            return 0.0
        end = self._finished_at if self._finished_at is not None else time.monotonic()
        return max(0.0, end - self._started_at)


def _command(value: Any) -> list[str]:
    if not isinstance(value, list) or not value or any(not isinstance(item, str) for item in value):
        raise ValueError("process watcher `command` must be a non-empty array of strings")
    if not value[0].strip():
        raise ValueError("process watcher command executable cannot be blank")
    return list(value)


def _cwd(value: Any, inherited: str) -> str:
    if value is None:
        selected = inherited or os.getcwd()
    elif isinstance(value, str) and value.strip():
        selected = os.path.abspath(os.path.expanduser(value))
    else:
        raise ValueError("process watcher `cwd` must be a non-empty path string")
    if not Path(selected).is_dir():
        raise ValueError(f"process watcher cwd is not a directory: {selected}")
    return selected


def _name(value: Any, executable: str) -> str:
    if value is None:
        return Path(executable).stem[:80] or "Process"
    if not isinstance(value, str) or not value.strip():
        raise ValueError("process watcher `name` must be a non-empty string")
    selected = value.strip()[:80]
    if any(unicodedata.category(character).startswith("C") for character in selected):
        raise ValueError("process watcher `name` must be one plain-text line")
    return selected


def _boolean(value: Any, name: str) -> bool:
    if not isinstance(value, bool):
        raise ValueError(f"process watcher `{name}` must be a boolean")
    return value


def _integer(value: Any, name: str, minimum: int, maximum: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or not minimum <= value <= maximum:
        raise ValueError(f"process watcher `{name}` must be from {minimum} through {maximum}")
    return value


def _environment(value: Any) -> dict[str, str]:
    if value is None:
        return {}
    if not isinstance(value, dict) or any(
        not isinstance(key, str) or not isinstance(item, str) for key, item in value.items()
    ):
        raise ValueError("process watcher `environment` must map strings to strings")
    return dict(value)


def _clean_line(raw: str) -> str:
    clean = ANSI.sub("", raw.rstrip("\r\n"))
    clean = "".join(
        character
        if character == "\t" or not unicodedata.category(character).startswith("C")
        else "�"
        for character in clean
    )
    return clean[:MAX_LINE_CHARACTERS]


def _display_command(command: list[str]) -> str:
    if os.name == "nt":
        rendered = subprocess.list2cmdline(command)
    else:
        rendered = shlex.join(command)
    return rendered[:500]


def _status(
    phase: str,
    code: int | None,
    error: str | None,
    elapsed: float,
) -> tuple[str, str]:
    if phase == "idle":
        return "Ready — press r to run", "theme:muted"
    if phase == "starting":
        return "Starting", "theme:warning"
    if phase == "running":
        return f"Running · {_duration(elapsed)}", "theme:accent"
    if phase == "stopping":
        return "Stopping", "theme:warning"
    if phase == "stopped":
        return f"Stopped · {_duration(elapsed)}", "theme:muted"
    if phase == "failed":
        return error or "Failed", "theme:error"
    if code == 0:
        return f"Finished successfully · {_duration(elapsed)}", "theme:success"
    return f"Exited {code} · {_duration(elapsed)}", "theme:error"


def _outcome(name: str, code: int, elapsed: float) -> str:
    if code == 0:
        return f"{name} finished successfully in {_duration(elapsed)}"
    return f"{name} exited with status {code} after {_duration(elapsed)}"


def _duration(seconds: float) -> str:
    rounded = max(0, int(seconds))
    minutes, second = divmod(rounded, 60)
    hours, minute = divmod(minutes, 60)
    if hours:
        return f"{hours}h {minute:02d}m {second:02d}s"
    if minutes:
        return f"{minute}m {second:02d}s"
    return f"{second}s"


def _watch_line(text: str) -> str:
    clean = " ".join(text.split()) or "process failed"
    while len(clean.encode("utf-8")) > 1_024:
        clean = clean[:-1]
    return clean
