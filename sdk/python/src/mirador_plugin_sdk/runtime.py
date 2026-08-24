"""Thread-safe runtime for Mirador's JSON-lines process protocol."""

from __future__ import annotations

import io
import json
import sys
import threading
import traceback
import unicodedata
from collections.abc import Mapping
from typing import Any, BinaryIO, TextIO

from .model import Frame, KeyEvent, MouseEvent, key_event, mouse_event

PROTOCOL_VERSION = 1
# Informational only: wire compatibility is negotiated with PROTOCOL_VERSION.
FIRST_SUPPORTED_MIRADOR_VERSION = "1.6.0"
MAX_MESSAGE_BYTES = 8 * 1024 * 1024


class ProtocolError(RuntimeError):
    """The host or plugin violated the negotiated wire contract."""


class _ReservedStdout(io.TextIOBase):
    def write(self, text: str) -> int:
        raise RuntimeError("stdout is reserved for Mirador protocol messages; use log()")


class Plugin:
    """Override callbacks and publish immutable full-frame snapshots."""

    title = "Plugin"
    refresh_ms = 100

    def __init__(self) -> None:
        self._runtime: Runtime | None = None

    def _attach(self, runtime: Runtime) -> None:
        if self._runtime is not None:
            raise RuntimeError("a Plugin instance can only run once")
        self._runtime = runtime

    def publish(self, frame: Frame) -> None:
        if self._runtime is None:
            raise RuntimeError("publish() is only available while the plugin is running")
        self._runtime.publish(frame)

    def error(self, message: str, *, fatal: bool = False) -> None:
        if self._runtime is None:
            raise RuntimeError("error() is only available while the plugin is running")
        self._runtime.error(message, fatal=fatal)

    def log(self, message: object) -> None:
        if self._runtime is None:
            print(message, file=sys.stderr, flush=True)
        else:
            self._runtime.log(message)

    def watch(self, text: str) -> None:
        """Place one completed, notable event in Mirador's Watch Log."""

        if self._runtime is None:
            raise RuntimeError("watch() is only available while the plugin is running")
        self._runtime.watch(text)

    def on_start(self, config: Mapping[str, Any], cwd: str) -> None:
        pass

    def on_resize(self, columns: int, rows: int) -> None:
        pass

    def on_focus(self, focused: bool) -> None:
        pass

    def on_key(self, event: KeyEvent) -> None:
        pass

    def on_paste(self, text: str) -> None:
        pass

    def on_mouse(self, event: MouseEvent) -> None:
        pass

    def on_tick(self) -> None:
        pass

    def on_shutdown(self) -> None:
        pass


class Runtime:
    def __init__(
        self,
        plugin: Plugin,
        stdin: BinaryIO,
        stdout: BinaryIO,
        stderr: TextIO,
    ) -> None:
        self.plugin = plugin
        self.stdin = stdin
        self.stdout = stdout
        self.stderr = stderr
        self._write_lock = threading.Lock()
        self._revision = 0
        self._started = False
        self._stopped = False
        plugin._attach(self)

    def run(self) -> int:
        try:
            hello = self._read_message()
            if hello is None:
                raise ProtocolError("host closed stdin before `hello`")
            self._start(hello)

            while True:
                message = self._read_message()
                if message is None:
                    break
                if self._dispatch(message):
                    break
            return 0
        except (ProtocolError, ValueError) as error:
            self.error(str(error), fatal=True)
            return 2
        except Exception as error:  # plugin exceptions must not disappear
            traceback.print_exc(file=self.stderr)
            self.error(f"unhandled plugin error: {error}", fatal=True)
            return 1
        finally:
            self._shutdown()

    def publish(self, frame: Frame) -> None:
        if not self._started or self._stopped:
            return
        with self._write_lock:
            self._revision += 1
            self._write_unlocked(frame.to_wire(self._revision))

    def error(self, message: str, *, fatal: bool = False) -> None:
        with self._write_lock:
            self._write_unlocked({"type": "error", "message": str(message), "fatal": fatal})

    def log(self, message: object) -> None:
        print(message, file=self.stderr, flush=True)

    def watch(self, text: str) -> None:
        if not self._started or self._stopped:
            return
        text = _watch_text(text)
        with self._write_lock:
            self._write_unlocked({"type": "watch", "text": text})

    def _start(self, hello: Mapping[str, Any]) -> None:
        if hello.get("type") != "hello":
            raise ProtocolError("first host message must be `hello`")
        if hello.get("protocol") != PROTOCOL_VERSION:
            received = hello.get("protocol")
            raise ProtocolError(
                f"host protocol {received!r} is incompatible with SDK protocol {PROTOCOL_VERSION}"
            )
        config = hello.get("config", {})
        if not isinstance(config, dict):
            raise ProtocolError("`hello.config` must be an object")
        cwd = hello.get("cwd", "")
        if not isinstance(cwd, str):
            raise ProtocolError("`hello.cwd` must be a string")
        if not isinstance(self.plugin.title, str) or not self.plugin.title:
            raise ValueError("plugin title must be a non-empty string")
        if isinstance(self.plugin.refresh_ms, bool) or not isinstance(self.plugin.refresh_ms, int):
            raise ValueError("plugin refresh_ms must be an integer")

        self._started = True
        self._write(
            {
                "type": "ready",
                "protocol": PROTOCOL_VERSION,
                "title": self.plugin.title,
                "refresh_ms": self.plugin.refresh_ms,
            }
        )
        self.plugin.on_start(config, cwd)

    def _dispatch(self, message: Mapping[str, Any]) -> bool:
        kind = message.get("type")
        if kind == "resize":
            self.plugin.on_resize(
                _u16(message, "columns", minimum=1),
                _u16(message, "rows", minimum=1),
            )
        elif kind == "focus":
            focused = message.get("focused")
            if not isinstance(focused, bool):
                raise ProtocolError("`focus.focused` must be a boolean")
            self.plugin.on_focus(focused)
        elif kind == "key":
            self.plugin.on_key(key_event(message))
        elif kind == "paste":
            text = message.get("text")
            if not isinstance(text, str):
                raise ProtocolError("`paste.text` must be a string")
            self.plugin.on_paste(text)
        elif kind == "mouse":
            self.plugin.on_mouse(mouse_event(message))
        elif kind == "tick":
            self.plugin.on_tick()
        elif kind == "shutdown":
            return True
        else:
            raise ProtocolError(f"unknown host message type {kind!r}")
        return False

    def _shutdown(self) -> None:
        if self._stopped:
            return
        self._stopped = True
        if self._started:
            try:
                self.plugin.on_shutdown()
            except Exception:
                traceback.print_exc(file=self.stderr)

    def _read_message(self) -> Mapping[str, Any] | None:
        data = self.stdin.readline(MAX_MESSAGE_BYTES + 1)
        if not data:
            return None
        if len(data) > MAX_MESSAGE_BYTES:
            raise ProtocolError(f"host message exceeds {MAX_MESSAGE_BYTES} bytes")
        if not data.endswith(b"\n"):
            raise ProtocolError("host message is not newline-terminated")
        try:
            value = json.loads(data)
        except (UnicodeDecodeError, json.JSONDecodeError) as error:
            raise ProtocolError(f"invalid host JSON: {error}") from error
        if not isinstance(value, dict):
            raise ProtocolError("host message must be a JSON object")
        return value

    def _write(self, message: Mapping[str, Any]) -> None:
        with self._write_lock:
            self._write_unlocked(message)

    def _write_unlocked(self, message: Mapping[str, Any]) -> None:
        data = (
            json.dumps(
                message,
                ensure_ascii=False,
                separators=(",", ":"),
                allow_nan=False,
            ).encode("utf-8")
            + b"\n"
        )
        if len(data) > MAX_MESSAGE_BYTES:
            raise ValueError(f"plugin message exceeds {MAX_MESSAGE_BYTES} bytes")
        self.stdout.write(data)
        self.stdout.flush()


def run(
    plugin: Plugin,
    *,
    stdin: BinaryIO | None = None,
    stdout: BinaryIO | None = None,
    stderr: TextIO | None = None,
) -> int:
    """Run until the host closes the stream or sends `shutdown`."""

    source = stdin if stdin is not None else sys.stdin.buffer
    destination = stdout if stdout is not None else sys.stdout.buffer
    diagnostics = stderr if stderr is not None else sys.stderr
    original_stdout = sys.stdout
    sys.stdout = _ReservedStdout()
    try:
        return Runtime(plugin, source, destination, diagnostics).run()
    finally:
        sys.stdout = original_stdout


def _u16(message: Mapping[str, Any], key: str, *, minimum: int = 0) -> int:
    value = message.get(key)
    if isinstance(value, bool) or not isinstance(value, int) or not minimum <= value <= 65_535:
        raise ProtocolError(f"`{key}` must be an integer from {minimum} through 65535")
    return value


def _watch_text(value: object) -> str:
    if not isinstance(value, str):
        raise ValueError("watch text must be a string")
    if not value.strip() or len(value.encode("utf-8")) > 1_024:
        raise ValueError("watch text must be one non-empty line of at most 1024 UTF-8 bytes")
    if any(unicodedata.category(character) == "Cc" for character in value):
        raise ValueError("watch text must not contain control characters")
    return value
