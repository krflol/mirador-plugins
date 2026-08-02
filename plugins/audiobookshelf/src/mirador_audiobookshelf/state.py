"""Small non-secret state journal for playback recovery and preferences."""

from __future__ import annotations

import json
import os
import sys
import tempfile
import threading
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

MAX_STATE_BYTES = 64 * 1024


@dataclass(frozen=True, slots=True)
class PendingProgress:
    server: str
    item_id: str
    current_time: float
    duration: float
    finished: bool
    saved_at: float = field(default_factory=time.time)


@dataclass(frozen=True, slots=True)
class SavedState:
    selected_library_id: str | None = None
    speed: float = 1.0
    pending: PendingProgress | None = None


class StateStore:
    def __init__(self, path: Path) -> None:
        self.path = path
        self._lock = threading.Lock()

    def load(self) -> SavedState:
        with self._lock:
            try:
                if self.path.stat().st_size > MAX_STATE_BYTES:
                    return SavedState()
                value = json.loads(self.path.read_text(encoding="utf-8"))
            except (FileNotFoundError, OSError, UnicodeError, json.JSONDecodeError):
                return SavedState()
        if not isinstance(value, dict):
            return SavedState()
        selected = value.get("selected_library_id")
        if not isinstance(selected, str) or not selected or len(selected) > 256:
            selected = None
        speed = _number(value.get("speed"), default=1.0)
        speed = min(3.0, max(0.5, speed))
        return SavedState(
            selected_library_id=selected,
            speed=speed,
            pending=_pending(value.get("pending")),
        )

    def save(self, state: SavedState) -> None:
        value = asdict(state)
        encoded = json.dumps(value, ensure_ascii=False, indent=2) + "\n"
        if len(encoded.encode("utf-8")) > MAX_STATE_BYTES:
            raise ValueError("Audiobookshelf state exceeded its 64 KiB limit")
        with self._lock:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            descriptor, temporary = tempfile.mkstemp(
                prefix=f".{self.path.name}.",
                suffix=".tmp",
                dir=self.path.parent,
                text=True,
            )
            try:
                with os.fdopen(descriptor, "w", encoding="utf-8", newline="\n") as stream:
                    stream.write(encoded)
                    stream.flush()
                    os.fsync(stream.fileno())
                os.replace(temporary, self.path)
            except Exception:
                try:
                    os.unlink(temporary)
                except OSError:
                    pass
                raise


def default_state_path() -> Path:
    if sys.platform == "win32":
        root = Path(os.environ.get("APPDATA", Path.home() / "AppData" / "Roaming"))
    elif sys.platform == "darwin":
        root = Path.home() / "Library" / "Application Support"
    else:
        root = Path(os.environ.get("XDG_DATA_HOME", Path.home() / ".local" / "share"))
    return root / "mirador" / "plugins" / "audiobookshelf.json"


def _pending(value: Any) -> PendingProgress | None:
    if not isinstance(value, dict):
        return None
    server = value.get("server")
    item_id = value.get("item_id")
    if not isinstance(server, str) or not server or len(server) > 2_048:
        return None
    if not isinstance(item_id, str) or not item_id or len(item_id) > 256:
        return None
    duration = max(0.0, _number(value.get("duration")))
    current = max(0.0, _number(value.get("current_time")))
    if duration:
        current = min(current, duration)
    return PendingProgress(
        server=server,
        item_id=item_id,
        current_time=current,
        duration=duration,
        finished=value.get("finished") is True,
        saved_at=max(0.0, _number(value.get("saved_at"))),
    )


def _number(value: Any, *, default: float = 0.0) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return default
    selected = float(value)
    if selected != selected or selected in {float("inf"), float("-inf")}:
        return default
    return selected
