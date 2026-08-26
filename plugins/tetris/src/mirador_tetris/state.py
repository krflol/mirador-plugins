"""Small atomic record store owned entirely by the Tetris plugin."""

from __future__ import annotations

import json
import os
import sys
import tempfile
import threading
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

MAX_STATE_BYTES = 16 * 1024


@dataclass(frozen=True, slots=True)
class Records:
    high_score: int = 0
    best_lines: int = 0
    best_level: int = 1
    games_played: int = 0


class StateStore:
    def __init__(self, path: Path) -> None:
        self.path = path
        self._lock = threading.Lock()

    def load(self) -> Records:
        with self._lock:
            try:
                if self.path.stat().st_size > MAX_STATE_BYTES:
                    return Records()
                value = json.loads(self.path.read_text(encoding="utf-8"))
            except (FileNotFoundError, OSError, UnicodeError, json.JSONDecodeError):
                return Records()
        if not isinstance(value, dict):
            return Records()
        return Records(
            high_score=_counter(value.get("high_score")),
            best_lines=_counter(value.get("best_lines")),
            best_level=max(1, _counter(value.get("best_level"))),
            games_played=_counter(value.get("games_played")),
        )

    def save(self, records: Records) -> None:
        encoded = json.dumps(asdict(records), ensure_ascii=False, indent=2) + "\n"
        if len(encoded.encode("utf-8")) > MAX_STATE_BYTES:
            raise ValueError("Tetris state exceeded its 16 KiB limit")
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
    return root / "mirador" / "plugins" / "tetris.json"


def _counter(value: Any) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        return 0
    return min(2**63 - 1, max(0, value))
