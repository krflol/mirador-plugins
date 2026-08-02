"""Cross-platform mpv JSON-IPC playback without terminal ownership."""

from __future__ import annotations

import json
import math
import os
import signal
import socket
import subprocess
import tempfile
import threading
import time
import uuid
from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any, BinaryIO, cast

MAX_IPC_LINE_BYTES = 1024 * 1024
CONNECT_TIMEOUT = 5.0
WINDOWS_PIPE_READ_BYTES = 64 * 1024
WINDOWS_PIPE_POLL_SECONDS = 0.01


class PlayerError(RuntimeError):
    """mpv was unavailable or its local IPC failed."""


@dataclass(frozen=True, slots=True)
class PlayerTrack:
    url: str
    start_offset: float
    duration: float
    title: str = ""


@dataclass(frozen=True, slots=True)
class Playback:
    active: bool = False
    loaded: bool = False
    paused: bool = True
    position: float = 0.0
    duration: float = 0.0
    speed: float = 1.0
    track_index: int = 0
    error: str | None = None

    @property
    def playing(self) -> bool:
        return self.active and self.loaded and not self.paused


PlayerCallback = Callable[[Playback, str], None]


class MpvPlayer:
    """Own one hidden mpv process and its private local IPC endpoint."""

    def __init__(
        self,
        callback: PlayerCallback,
        *,
        command: Sequence[str] = ("mpv",),
        connect_timeout: float = CONNECT_TIMEOUT,
    ) -> None:
        if not command or any(not isinstance(item, str) or not item for item in command):
            raise ValueError("mpv command must be a non-empty argv")
        self._callback = callback
        self._command = tuple(command)
        self._connect_timeout = min(30.0, max(0.1, connect_timeout))
        self._lifecycle_lock = threading.RLock()
        self._lock = threading.RLock()
        self._write_lock = threading.Lock()
        self._process: subprocess.Popen[bytes] | None = None
        self._stream: BinaryIO | None = None
        self._socket: socket.socket | None = None
        self._temporary: tempfile.TemporaryDirectory[str] | None = None
        self._reader: threading.Thread | None = None
        self._request_id = 0
        self._closing = False
        self._tracks: tuple[PlayerTrack, ...] = ()
        self._pending_load: tuple[int, float, bool] | None = None
        self._playback = Playback()

    def snapshot(self) -> Playback:
        with self._lock:
            return self._playback

    def start(self) -> None:
        with self._lifecycle_lock:
            self._start_process()

    def _start_process(self) -> None:
        with self._lock:
            if self._process is not None and self._process.poll() is None:
                return
            stale_stream = self._stream
            stale_socket = self._socket
            stale_reader = self._reader
            self._stream = None
            self._socket = None
            self._reader = None
            self._process = None
        if stale_stream is not None:
            try:
                stale_stream.close()
            except OSError:
                pass
        if stale_socket is not None:
            try:
                stale_socket.close()
            except OSError:
                pass
        if stale_reader is not None and stale_reader is not threading.current_thread():
            stale_reader.join(timeout=0.2)
        self._cleanup_endpoint()

        with self._lock:
            self._closing = False
            endpoint = self._new_endpoint()
            arguments = [
                *self._command,
                "--no-config",
                "--idle=yes",
                "--pause=yes",
                "--no-video",
                "--terminal=no",
                "--input-terminal=no",
                "--input-default-bindings=no",
                "--input-vo-keyboard=no",
                "--really-quiet",
                f"--input-ipc-server={endpoint}",
            ]
            kwargs: dict[str, Any] = {
                "stdin": subprocess.DEVNULL,
                "stdout": subprocess.DEVNULL,
                "stderr": subprocess.DEVNULL,
            }
            if os.name == "nt":
                kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
            else:
                kwargs["start_new_session"] = True
            try:
                self._process = subprocess.Popen(arguments, **kwargs)
            except OSError as error:
                self._cleanup_endpoint()
                raise PlayerError(f"could not start mpv: {_one_line(error)}") from None

        try:
            stream = self._connect(endpoint)
        except Exception:
            self.shutdown()
            raise
        with self._lock:
            self._stream = stream
        try:
            # A blocking read on a Windows named pipe can monopolize Python's
            # bidirectional file handle. Subscribe before the reader starts so
            # startup cannot race its first writes against that read.
            for identifier, name in enumerate(("pause", "time-pos", "speed"), start=1):
                self._send(["observe_property", identifier, name])
        except Exception:
            self.shutdown()
            raise
        with self._lock:
            self._reader = threading.Thread(
                target=self._read_loop,
                name="mirador-audiobookshelf-mpv",
                daemon=True,
            )
            self._reader.start()

    def load(
        self,
        tracks: Sequence[PlayerTrack],
        *,
        position: float,
        duration: float,
        speed: float,
    ) -> None:
        selected = tuple(tracks)
        if not selected:
            raise PlayerError("this book has no playable tracks")
        if len(selected) > 2_000:
            raise PlayerError("this book has more than 2,000 tracks")
        self.start()
        target = min(max(0.0, position), max(0.0, duration)) if duration else 0.0
        index, within = _track_position(selected, target)
        with self._lock:
            self._tracks = selected
            self._playback = Playback(
                active=True,
                loaded=False,
                paused=True,
                position=target,
                duration=max(0.0, duration),
                speed=min(3.0, max(0.5, speed)),
                track_index=index,
            )
        self._load_track(index, within, play_after=True)
        self._publish("changed")

    def toggle(self) -> None:
        state = self.snapshot()
        if not state.active:
            return
        self._send(["set_property", "pause", not state.paused])

    def seek(self, position: float) -> None:
        with self._lock:
            if not self._playback.active or not self._tracks:
                return
            target = min(max(0.0, position), self._playback.duration)
            index, within = _track_position(self._tracks, target)
            same_track = index == self._playback.track_index and self._playback.loaded
            play_after = not self._playback.paused
            self._playback = replace(
                self._playback,
                position=target,
                track_index=index,
            )
        if same_track:
            self._send(["set_property", "time-pos", within])
        else:
            self._load_track(index, within, play_after=play_after)
        self._publish("changed")

    def set_speed(self, speed: float) -> None:
        selected = min(3.0, max(0.5, speed))
        with self._lock:
            if not self._playback.active:
                return
            self._playback = replace(self._playback, speed=selected)
        self._send(["set_property", "speed", selected])
        self._publish("changed")

    def stop(self) -> None:
        with self._lock:
            if not self._playback.active:
                return
            self._pending_load = None
            self._tracks = ()
            self._playback = replace(
                self._playback,
                active=False,
                loaded=False,
                paused=True,
            )
        self._send(["stop"])
        self._publish("stopped")

    def shutdown(self) -> None:
        with self._lifecycle_lock:
            self._shutdown_process()

    def _shutdown_process(self) -> None:
        with self._lock:
            self._closing = True
            process = self._process
            stream = self._stream
            reader = self._reader
        if stream is not None:
            try:
                self._send(["quit"])
            except PlayerError:
                pass
            try:
                stream.close()
            except OSError:
                pass
        if process is not None:
            try:
                process.wait(timeout=2)
            except subprocess.TimeoutExpired:
                _terminate_process(process)
        with self._lock:
            self._stream = None
            self._process = None
            self._reader = None
            self._tracks = ()
            self._pending_load = None
            self._playback = Playback()
            connected = self._socket
            self._socket = None
        if connected is not None:
            try:
                connected.close()
            except OSError:
                pass
        if reader is not None and reader is not threading.current_thread():
            reader.join(timeout=1)
        self._cleanup_endpoint()

    def _load_track(self, index: int, within: float, *, play_after: bool) -> None:
        with self._lock:
            if not 0 <= index < len(self._tracks):
                raise PlayerError("audio track index is out of range")
            track = self._tracks[index]
            self._pending_load = (index, max(0.0, within), play_after)
            self._playback = replace(
                self._playback,
                active=True,
                loaded=False,
                paused=True,
                track_index=index,
                position=track.start_offset + max(0.0, within),
                error=None,
            )
        self._send(["set_property", "pause", True])
        self._send(["loadfile", track.url, "replace"])

    def _new_endpoint(self) -> str:
        identifier = uuid.uuid4().hex
        if os.name == "nt":
            return rf"\\.\pipe\mirador-audiobookshelf-{identifier}"
        self._temporary = tempfile.TemporaryDirectory(prefix="mirador-audiobookshelf-")
        return str(Path(self._temporary.name) / "mpv.sock")

    def _connect(self, endpoint: str) -> BinaryIO:
        deadline = time.monotonic() + self._connect_timeout
        last_error: OSError | None = None
        while time.monotonic() < deadline:
            process = self._process
            if process is None or process.poll() is not None:
                raise PlayerError("mpv exited before its control channel became ready")
            try:
                if os.name == "nt":
                    return open(endpoint, "r+b", buffering=0)
                family = cast(Any, socket).AF_UNIX
                connected = socket.socket(family, socket.SOCK_STREAM)
                try:
                    connected.connect(endpoint)
                except OSError:
                    connected.close()
                    raise
                self._socket = connected
                return cast(BinaryIO, connected.makefile("rwb", buffering=0))
            except OSError as error:
                last_error = error
                time.sleep(0.05)
        detail = _one_line(last_error) if last_error is not None else "timed out"
        raise PlayerError(f"could not connect to mpv control channel: {detail}")

    def _send(self, command: Sequence[Any]) -> None:
        with self._lock:
            stream = self._stream
            self._request_id += 1
            request_id = self._request_id
        if stream is None:
            raise PlayerError("mpv control channel is not connected")
        encoded = (
            json.dumps(
                {"command": list(command), "request_id": request_id},
                ensure_ascii=False,
                separators=(",", ":"),
            ).encode("utf-8")
            + b"\n"
        )
        try:
            with self._write_lock:
                stream.write(encoded)
                stream.flush()
        except (OSError, ValueError):
            raise PlayerError("mpv control channel closed") from None

    def _read_loop(self) -> None:
        try:
            if os.name == "nt":
                self._read_windows_pipe()
                return
            while True:
                with self._lock:
                    stream = self._stream
                    closing = self._closing
                if stream is None or closing:
                    return
                line = stream.readline(MAX_IPC_LINE_BYTES + 1)
                if not line:
                    if not closing:
                        self._fail("mpv control channel closed")
                    return
                if len(line) > MAX_IPC_LINE_BYTES:
                    self._fail("mpv sent an oversized control message")
                    return
                if not self._receive_line(line):
                    return
        except (OSError, ValueError) as error:
            with self._lock:
                closing = self._closing
            if not closing:
                self._fail(f"mpv control channel failed: {_one_line(error)}")

    def _read_windows_pipe(self) -> None:
        """Poll a named pipe so a blocking read cannot prevent concurrent writes."""
        pending = bytearray()
        while True:
            with self._lock:
                stream = self._stream
                closing = self._closing
            if stream is None or closing:
                return
            available = _windows_pipe_available(stream)
            if available == 0:
                time.sleep(WINDOWS_PIPE_POLL_SECONDS)
                continue
            chunk = stream.read(min(available, WINDOWS_PIPE_READ_BYTES))
            if not chunk:
                if not closing:
                    self._fail("mpv control channel closed")
                return
            pending.extend(chunk)
            while True:
                newline = pending.find(b"\n")
                if newline < 0:
                    break
                line = bytes(pending[: newline + 1])
                del pending[: newline + 1]
                if len(line) > MAX_IPC_LINE_BYTES:
                    self._fail("mpv sent an oversized control message")
                    return
                if not self._receive_line(line):
                    return
            if len(pending) > MAX_IPC_LINE_BYTES:
                self._fail("mpv sent an oversized control message")
                return

    def _receive_line(self, line: bytes) -> bool:
        try:
            message = json.loads(line.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            self._fail("mpv sent an invalid control message")
            return False
        if isinstance(message, dict):
            self._handle_message(message)
        return True

    def _handle_message(self, message: dict[str, Any]) -> None:
        event = message.get("event")
        if event == "property-change":
            self._property(message.get("name"), message.get("data"))
            return
        if event == "file-loaded":
            with self._lock:
                pending = self._pending_load
                self._pending_load = None
                if pending is None:
                    return
                index, within, play_after = pending
                if index != self._playback.track_index:
                    return
                self._playback = replace(
                    self._playback,
                    active=True,
                    loaded=True,
                    paused=not play_after,
                    position=self._tracks[index].start_offset + within,
                )
                speed = self._playback.speed
            if within > 0.0:
                self._send(["set_property", "time-pos", within])
            self._send(["set_property", "speed", speed])
            self._send(["set_property", "pause", not play_after])
            self._publish("changed")
            return
        if event != "end-file":
            return
        reason = message.get("reason")
        if reason == "eof":
            with self._lock:
                next_index = self._playback.track_index + 1
                has_next = next_index < len(self._tracks)
            if has_next:
                self._load_track(next_index, 0.0, play_after=True)
                return
            with self._lock:
                self._playback = replace(
                    self._playback,
                    active=False,
                    loaded=False,
                    paused=True,
                    position=self._playback.duration,
                )
            self._publish("ended")
        elif reason == "error":
            self._fail("mpv could not play this audio track")

    def _property(self, name: Any, value: Any) -> None:
        changed = False
        with self._lock:
            state = self._playback
            if name == "pause" and isinstance(value, bool):
                self._playback = replace(state, paused=value)
                changed = True
            elif name == "speed" and _finite(value):
                self._playback = replace(state, speed=min(3.0, max(0.5, float(value))))
                changed = True
            elif name == "time-pos" and _finite(value) and self._tracks and state.loaded:
                track = self._tracks[state.track_index]
                local = min(max(0.0, float(value)), max(0.0, track.duration))
                self._playback = replace(
                    state,
                    position=min(state.duration, track.start_offset + local),
                )
                changed = True
        if changed:
            self._publish("changed")

    def _fail(self, message: str) -> None:
        with self._lock:
            self._pending_load = None
            self._playback = replace(
                self._playback,
                active=False,
                loaded=False,
                paused=True,
                error=_one_line(message),
            )
        self._publish("error")

    def _publish(self, event: str) -> None:
        with self._lock:
            snapshot = self._playback
        try:
            self._callback(snapshot, event)
        except Exception:
            # A host callback must not kill the IPC reader and strand mpv.
            pass

    def _cleanup_endpoint(self) -> None:
        temporary = self._temporary
        self._temporary = None
        if temporary is not None:
            try:
                temporary.cleanup()
            except OSError:
                pass


def _track_position(tracks: Sequence[PlayerTrack], position: float) -> tuple[int, float]:
    index = 0
    for candidate, track in enumerate(tracks):
        if track.start_offset <= position:
            index = candidate
        else:
            break
    within = max(0.0, position - tracks[index].start_offset)
    if tracks[index].duration > 0.0:
        within = min(within, tracks[index].duration)
    return index, within


def _terminate_process(process: subprocess.Popen[bytes]) -> None:
    if process.poll() is not None:
        return
    if os.name == "nt":
        system_root = os.environ.get("SystemRoot", r"C:\Windows")
        taskkill = str(Path(system_root) / "System32" / "taskkill.exe")
        subprocess.run(
            [taskkill, "/PID", str(process.pid), "/T", "/F"],
            check=False,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    else:
        kill_group = cast(Any, os).killpg
        kill_signal = cast(Any, signal).SIGKILL
        try:
            kill_group(process.pid, signal.SIGTERM)
        except ProcessLookupError:
            return
        try:
            process.wait(timeout=1)
        except subprocess.TimeoutExpired:
            try:
                kill_group(process.pid, kill_signal)
            except ProcessLookupError:
                pass


def _finite(value: Any) -> bool:
    return (
        not isinstance(value, bool)
        and isinstance(value, (int, float))
        and math.isfinite(float(value))
    )


def _windows_pipe_available(stream: BinaryIO) -> int:
    """Return bytes ready on a Windows named pipe without starting a blocking read."""
    if os.name != "nt":
        raise OSError("Windows named-pipe polling is unavailable on this platform")
    import ctypes
    import msvcrt

    available = ctypes.c_ulong()
    kernel32 = cast(Any, ctypes).windll.kernel32
    handle = ctypes.c_void_p(cast(Any, msvcrt).get_osfhandle(stream.fileno()))
    succeeded = kernel32.PeekNamedPipe(
        handle,
        None,
        0,
        None,
        ctypes.byref(available),
        None,
    )
    if not succeeded:
        code = int(kernel32.GetLastError())
        raise OSError(code, f"PeekNamedPipe failed with Windows error {code}")
    return int(available.value)


def _one_line(value: object) -> str:
    return " ".join(str(value).split())[:500] or "unknown player error"
