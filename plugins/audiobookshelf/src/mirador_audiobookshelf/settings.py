"""Validated plugin configuration with environment-only credentials."""

from __future__ import annotations

import os
import re
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .api import normalize_server_url
from .state import default_state_path

ENVIRONMENT_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]{0,127}\Z")


@dataclass(frozen=True, slots=True)
class Credentials:
    token: str | None
    username: str | None
    password: str | None


@dataclass(frozen=True, slots=True)
class Settings:
    server: str
    token_env: str
    username_env: str
    password_env: str
    mpv_command: tuple[str, ...]
    refresh_seconds: int
    catalog_limit: int
    timeout_seconds: float
    preferred_library_id: str | None
    state_file: Path

    @classmethod
    def from_config(cls, config: Mapping[str, Any], cwd: str) -> Settings:
        forbidden = sorted({"token", "username", "password"}.intersection(config))
        if forbidden:
            names = ", ".join(f"`{name}`" for name in forbidden)
            raise ValueError(
                f"Audiobookshelf credentials cannot be stored in plugin config ({names}); "
                "use the environment variable settings instead"
            )
        server = config.get("server")
        if not isinstance(server, str):
            raise ValueError("Audiobookshelf `server` must be configured")
        state_value = config.get("state_file")
        if state_value is None:
            state_file = default_state_path()
        elif isinstance(state_value, str) and state_value.strip():
            state_file = Path(state_value).expanduser()
            if not state_file.is_absolute():
                state_file = Path(cwd or os.getcwd()) / state_file
        else:
            raise ValueError("Audiobookshelf `state_file` must be a non-empty path string")
        return cls(
            server=normalize_server_url(server),
            token_env=_environment_name(
                config.get("token_env", "MIRADOR_AUDIOBOOKSHELF_TOKEN"),
                "token_env",
            ),
            username_env=_environment_name(
                config.get("username_env", "MIRADOR_AUDIOBOOKSHELF_USERNAME"),
                "username_env",
            ),
            password_env=_environment_name(
                config.get("password_env", "MIRADOR_AUDIOBOOKSHELF_PASSWORD"),
                "password_env",
            ),
            mpv_command=_argv(config.get("mpv_command", ["mpv"])),
            refresh_seconds=_integer(
                config.get("refresh_seconds", 300),
                "refresh_seconds",
                30,
                3_600,
            ),
            catalog_limit=_integer(
                config.get("catalog_limit", 500),
                "catalog_limit",
                10,
                500,
            ),
            timeout_seconds=float(
                _integer(
                    config.get("timeout_seconds", 15),
                    "timeout_seconds",
                    1,
                    60,
                )
            ),
            preferred_library_id=_optional_text(config.get("library_id"), "library_id"),
            state_file=state_file.resolve(),
        )

    def credentials(self, environment: Mapping[str, str] | None = None) -> Credentials:
        selected = os.environ if environment is None else environment
        token = selected.get(self.token_env) or None
        username = selected.get(self.username_env) or None
        password = selected.get(self.password_env) or None
        if token:
            return Credentials(token=token, username=username, password=password)
        if not username or not password:
            raise ValueError(
                "Audiobookshelf credentials are missing; set "
                f"{self.token_env}, or both {self.username_env} and {self.password_env}"
            )
        return Credentials(token=None, username=username, password=password)


def _environment_name(value: Any, name: str) -> str:
    if not isinstance(value, str) or not ENVIRONMENT_NAME.fullmatch(value):
        raise ValueError(f"Audiobookshelf `{name}` must name an environment variable")
    return value


def _argv(value: Any) -> tuple[str, ...]:
    if (
        not isinstance(value, list)
        or not value
        or len(value) > 16
        or any(not isinstance(item, str) or not item for item in value)
    ):
        raise ValueError("Audiobookshelf `mpv_command` must be an argv of 1 through 16 strings")
    return tuple(value)


def _integer(value: Any, name: str, minimum: int, maximum: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or not minimum <= value <= maximum:
        raise ValueError(f"Audiobookshelf `{name}` must be from {minimum} through {maximum}")
    return value


def _optional_text(value: Any, name: str) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str) or not value.strip() or len(value) > 256:
        raise ValueError(f"Audiobookshelf `{name}` must be a non-empty short string")
    return value.strip()
