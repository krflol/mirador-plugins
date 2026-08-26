"""Validated, cross-platform configuration for the Tetris panel."""

from __future__ import annotations

import os
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .state import default_state_path

_ALLOWED_KEYS = {"seed", "show_ghost", "start_level", "state_file", "watch_high_scores"}


@dataclass(frozen=True, slots=True)
class Settings:
    start_level: int
    show_ghost: bool
    watch_high_scores: bool
    seed: int | None
    state_file: Path

    @classmethod
    def from_config(cls, config: Mapping[str, Any], cwd: str) -> Settings:
        unknown = sorted(set(config).difference(_ALLOWED_KEYS))
        if unknown:
            names = ", ".join(f"`{name}`" for name in unknown)
            raise ValueError(f"Tetris config contains unknown setting(s): {names}")
        state_value = config.get("state_file")
        if state_value is None:
            state_file = default_state_path()
        elif isinstance(state_value, str) and state_value.strip():
            state_file = Path(state_value).expanduser()
            if not state_file.is_absolute():
                state_file = Path(cwd or os.getcwd()) / state_file
        else:
            raise ValueError("Tetris `state_file` must be a non-empty path string")
        seed = config.get("seed")
        if seed is not None and (isinstance(seed, bool) or not isinstance(seed, int)):
            raise ValueError("Tetris `seed` must be an integer")
        return cls(
            start_level=_integer(config.get("start_level", 1), "start_level", 1, 20),
            show_ghost=_boolean(config.get("show_ghost", True), "show_ghost"),
            watch_high_scores=_boolean(
                config.get("watch_high_scores", True),
                "watch_high_scores",
            ),
            seed=seed,
            state_file=state_file.resolve(),
        )


def _integer(value: Any, name: str, minimum: int, maximum: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or not minimum <= value <= maximum:
        raise ValueError(f"Tetris `{name}` must be from {minimum} through {maximum}")
    return value


def _boolean(value: Any, name: str) -> bool:
    if not isinstance(value, bool):
        raise ValueError(f"Tetris `{name}` must be true or false")
    return value
