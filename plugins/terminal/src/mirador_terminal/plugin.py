"""Asynchronous terminal panel: PTY reader, VT emulator, frame publisher."""

from __future__ import annotations

import os
import threading
import time
from collections.abc import Callable, Mapping, Sequence
from typing import Any

from mirador_plugin_sdk import Binding, Frame, InputPolicy, KeyEvent, Line, MouseEvent, Plugin

from .backend import PtyBackend, default_command, spawn_backend
from .emulator import Emulator
from .keys import encode_key

BackendFactory = Callable[[Sequence[str], str, int, int], PtyBackend]


class TerminalPlugin(Plugin):
    title = "Terminal"
    refresh_ms = 16

    def __init__(self, backend_factory: BackendFactory = spawn_backend) -> None:
        super().__init__()
        self._backend_factory = backend_factory
        self._state_lock = threading.RLock()
        self._write_lock = threading.Lock()
        self._stop = threading.Event()
        self._dirty = threading.Event()
        self._backend: PtyBackend | None = None
        self._backend_generation = 0
        self._emulator = Emulator()
        self._command: list[str] = []
        self._cwd = ""
        self._columns = 80
        self._rows = 24
        self._scrollback = 2_000
        self._active = False
        self._exited = False
        self._error: str | None = None
        self._publisher: threading.Thread | None = None

    def on_start(self, config: Mapping[str, Any], cwd: str) -> None:
        self._command = _command(config.get("command"))
        self._cwd = _cwd(config.get("cwd"), cwd)
        self._scrollback = _integer(config.get("scrollback", 2_000), "scrollback", 100, 100_000)
        self._emulator = Emulator(self._columns, self._rows, self._scrollback)
        self._publisher = threading.Thread(
            target=self._publish_loop,
            name="mirador-terminal-render",
            daemon=True,
        )
        self._publisher.start()
        self._spawn_shell()
        self._request_frame()

    def on_resize(self, columns: int, rows: int) -> None:
        with self._state_lock:
            if (columns, rows) == (self._columns, self._rows):
                return
            self._columns, self._rows = columns, rows
            self._emulator.resize(columns, rows)
            backend = self._backend
        if backend is not None:
            try:
                backend.resize(columns, rows)
            except Exception as error:
                self._set_error(f"resizing PTY: {error}")
        self._request_frame()

    def on_key(self, event: KeyEvent) -> None:
        with self._state_lock:
            if not self._active and event.key == "Enter":
                self._active = True
                self._request_frame()
                return
            if self._active and event.key == "Ctrl+g":
                self._active = False
                self._request_frame()
                return
            if self._active and event.key == "Ctrl+x":
                # Mirador owns Ctrl+C absolutely. This deliberately unsupported
                # PTY experiment maps an ordinary plugin key to the child-side
                # interrupt byte instead.
                interrupt = True
            else:
                interrupt = False
            if not self._active and event.key in {"Shift+PageUp", "Shift+PageDown"}:
                self._emulator.scroll(-1 if event.key.endswith("PageUp") else 1)
                self._request_frame()
                return
            if not self._active and event.key == "r" and self._exited:
                restart = True
            else:
                restart = False
            application_cursor = self._emulator.application_cursor
            active = self._active
        if restart:
            self._spawn_shell()
            return
        if interrupt:
            self._write("\x03")
            return
        if not active:
            return
        encoded = encode_key(event, application_cursor=application_cursor)
        if encoded is not None:
            self._write(encoded)

    def on_paste(self, text: str) -> None:
        with self._state_lock:
            bracketed = self._emulator.bracketed_paste
        if bracketed:
            text = f"\x1b[200~{text}\x1b[201~"
        self._write(text)

    def on_mouse(self, event: MouseEvent) -> None:
        if event.kind not in {"scroll_up", "scroll_down"}:
            return
        with self._state_lock:
            self._emulator.scroll(-1 if event.kind == "scroll_up" else 1)
        self._request_frame()

    def on_shutdown(self) -> None:
        self._stop.set()
        self._dirty.set()
        with self._state_lock:
            backend, self._backend = self._backend, None
        if backend is not None:
            try:
                backend.close()
            except Exception as error:
                self.log(f"closing PTY: {error}")

    def _spawn_shell(self) -> None:
        with self._state_lock:
            previous, self._backend = self._backend, None
            self._backend_generation += 1
            generation = self._backend_generation
            self._exited = False
            self._error = None
            self._active = False
            self._emulator = Emulator(self._columns, self._rows, self._scrollback)
        if previous is not None:
            try:
                previous.close()
            except Exception:
                pass
        try:
            backend = self._backend_factory(
                self._command,
                self._cwd,
                self._columns,
                self._rows,
            )
        except Exception as error:
            self._set_error(f"starting {' '.join(self._command)}: {error}", exited=True)
            return
        with self._state_lock:
            if generation != self._backend_generation or self._stop.is_set():
                backend.close()
                return
            self._backend = backend
        threading.Thread(
            target=self._read_loop,
            args=(backend, generation),
            name="mirador-terminal-pty",
            daemon=True,
        ).start()
        self._request_frame()

    def _read_loop(self, backend: PtyBackend, generation: int) -> None:
        try:
            while not self._stop.is_set():
                text = backend.read(4096)
                if not text:
                    if not backend.is_alive():
                        break
                    # pywinpty can briefly return an empty read while the
                    # ConPTY child is still alive. Avoid spinning a CPU core.
                    self._stop.wait(0.01)
                    continue
                with self._state_lock:
                    if generation != self._backend_generation:
                        return
                    responses = self._emulator.feed(text)
                for response in responses:
                    self._write_to(backend, response)
                self._request_frame()
        except EOFError:
            pass
        except Exception as error:
            with self._state_lock:
                current = generation == self._backend_generation
            if current and not self._stop.is_set():
                self._set_error(f"reading PTY: {error}")
        finally:
            with self._state_lock:
                current = generation == self._backend_generation
                if current:
                    self._exited = True
                    self._active = False
                    if self._backend is backend:
                        self._backend = None
            if current:
                self._request_frame()

    def _write(self, text: str) -> None:
        with self._state_lock:
            backend = self._backend
        if backend is None:
            return
        self._write_to(backend, text)

    def _write_to(self, backend: PtyBackend, text: str) -> None:
        try:
            with self._write_lock:
                backend.write(text)
        except Exception as error:
            if not self._stop.is_set():
                self._set_error(f"writing PTY: {error}")

    def _set_error(self, message: str, *, exited: bool = False) -> None:
        with self._state_lock:
            self._error = message
            self._exited = self._exited or exited
            if exited:
                self._active = False
        self._request_frame()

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
            remaining = (1 / 60) - (time.monotonic() - last)
            if remaining > 0:
                self._stop.wait(remaining)
            if self._stop.is_set():
                return
            self.publish(self._snapshot())
            last = time.monotonic()

    def _snapshot(self) -> Frame:
        with self._state_lock:
            active = self._active
            exited = self._exited
            error = self._error
            lines = list(self._emulator.lines())
            if (error or exited) and lines:
                status = error or "shell exited; press r to restart"
                lines[-1] = Line.text(status, fg="theme:error" if error else "theme:muted")
            title = self._emulator.title[:80]
            cursor = self._emulator.cursor(active=active)

        if active:
            bindings = [
                Binding("Ctrl+G", "dashboard", True),
                Binding("Ctrl+X", "interrupt child", True),
                Binding("Shift+PgUp / PgDn", "scroll output"),
            ]
            policy = InputPolicy(
                capture=True,
                paste=True,
                mouse=True,
            )
        else:
            bindings = [
                Binding("Enter", "use terminal", True),
                Binding("Shift+PgUp / PgDn", "scroll output"),
            ]
            keys = ["Enter", "Shift+PageUp", "Shift+PageDown"]
            if exited:
                bindings.append(Binding("r", "restart", True))
                keys.append("r")
            policy = InputPolicy(keys=tuple(keys), mouse=True)
        counter = "active" if active else "exited" if exited else "ready"
        return Frame(
            lines=tuple(lines),
            title=title,
            counter=counter,
            bindings=tuple(bindings),
            input=policy,
            cursor=cursor,
        )


def _command(value: Any) -> list[str]:
    if value is None or value == []:
        return default_command()
    if not isinstance(value, list) or not value or any(not isinstance(item, str) for item in value):
        raise ValueError("terminal `command` must be a non-empty array of strings")
    if not value[0].strip():
        raise ValueError("terminal command executable cannot be blank")
    return list(value)


def _cwd(value: Any, inherited: str) -> str:
    if value is None:
        return inherited or os.getcwd()
    if not isinstance(value, str) or not value.strip():
        raise ValueError("terminal `cwd` must be a non-empty path string")
    return os.path.abspath(os.path.expanduser(value))


def _integer(value: Any, name: str, minimum: int, maximum: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or not minimum <= value <= maximum:
        raise ValueError(f"terminal `{name}` must be from {minimum} through {maximum}")
    return value
