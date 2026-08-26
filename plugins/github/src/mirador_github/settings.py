"""Strict GitHub panel settings; credentials are deliberately not configurable."""

from __future__ import annotations

import os
import re
import sys
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

REPOSITORY = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,37}[A-Za-z0-9])?/[A-Za-z0-9_.-]{1,100}\Z")
ENVIRONMENT_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]{0,127}\Z")
_ALLOWED = {
    "repository",
    "refresh_seconds",
    "max_pull_requests",
    "timeout_seconds",
    "token_env",
    "use_gh_auth",
    "gh_command",
    "state_file",
    "watch_checks",
    "watch_reviews",
}
_FORBIDDEN = {"token", "github_token", "pat", "password"}


@dataclass(frozen=True, slots=True)
class Settings:
    repository: str | None
    owner: str | None
    name: str | None
    refresh_seconds: int
    max_pull_requests: int
    timeout_seconds: float
    token_env: str
    use_gh_auth: bool
    gh_command: tuple[str, ...]
    state_file: Path
    watch_checks: bool
    watch_reviews: bool

    @classmethod
    def from_config(cls, config: Mapping[str, Any], cwd: str) -> Settings:
        forbidden = sorted(_FORBIDDEN.intersection(config))
        if forbidden:
            names = ", ".join(f"`{name}`" for name in forbidden)
            raise ValueError(
                f"GitHub credentials cannot be stored in plugin config ({names}); "
                "use the in-panel token form, an environment token, or `gh auth login`"
            )
        unknown = sorted(set(config).difference(_ALLOWED))
        if unknown:
            names = ", ".join(f"`{name}`" for name in unknown)
            raise ValueError(f"GitHub config contains unknown setting(s): {names}")
        repository_value = config.get("repository")
        repository = None if repository_value is None else normalize_repository(repository_value)
        owner, name = repository.split("/", 1) if repository is not None else (None, None)
        state_value = config.get("state_file")
        if state_value is None:
            state_file = default_state_path(repository)
        elif isinstance(state_value, str) and state_value.strip():
            state_file = Path(state_value).expanduser()
            if not state_file.is_absolute():
                state_file = Path(cwd or os.getcwd()) / state_file
        else:
            raise ValueError("GitHub `state_file` must be a non-empty path string")
        return cls(
            repository=repository,
            owner=owner,
            name=name,
            refresh_seconds=_integer(
                config.get("refresh_seconds", 60), "refresh_seconds", 30, 3_600
            ),
            max_pull_requests=_integer(
                config.get("max_pull_requests", 20), "max_pull_requests", 1, 50
            ),
            timeout_seconds=float(
                _integer(config.get("timeout_seconds", 15), "timeout_seconds", 1, 60)
            ),
            token_env=_environment_name(config.get("token_env", "GITHUB_TOKEN")),
            use_gh_auth=_boolean(config.get("use_gh_auth", True), "use_gh_auth"),
            gh_command=_argv(config.get("gh_command", ["gh"])),
            state_file=state_file.resolve(),
            watch_checks=_boolean(config.get("watch_checks", True), "watch_checks"),
            watch_reviews=_boolean(config.get("watch_reviews", True), "watch_reviews"),
        )

    def token(self, environment: Mapping[str, str] | None = None) -> str | None:
        selected = os.environ if environment is None else environment
        names = dict.fromkeys((self.token_env, "GH_TOKEN", "GITHUB_TOKEN"))
        for name in names:
            value = selected.get(name)
            if value and value.strip():
                return value.strip()
        return None


def normalize_repository(value: Any) -> str:
    if not isinstance(value, str) or not REPOSITORY.fullmatch(value.strip()):
        raise ValueError("GitHub `repository` must be written as `owner/name`")
    return value.strip()


def default_state_path(repository: str | None = None) -> Path:
    if sys.platform == "win32":
        root = Path(os.environ.get("APPDATA", Path.home() / "AppData" / "Roaming"))
    elif sys.platform == "darwin":
        root = Path.home() / "Library" / "Application Support"
    else:
        root = Path(os.environ.get("XDG_DATA_HOME", Path.home() / ".local" / "share"))
    if repository is None:
        filename = "github.json"
    else:
        owner, name = repository.split("/", 1)
        filename = f"github-{owner.casefold()}-{name.casefold()}.json"
    return root / "mirador" / "plugins" / filename


def _integer(value: Any, name: str, minimum: int, maximum: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or not minimum <= value <= maximum:
        raise ValueError(f"GitHub `{name}` must be from {minimum} through {maximum}")
    return value


def _boolean(value: Any, name: str) -> bool:
    if not isinstance(value, bool):
        raise ValueError(f"GitHub `{name}` must be true or false")
    return value


def _environment_name(value: Any) -> str:
    if not isinstance(value, str) or not ENVIRONMENT_NAME.fullmatch(value):
        raise ValueError("GitHub `token_env` must name an environment variable")
    return value


def _argv(value: Any) -> tuple[str, ...]:
    if (
        not isinstance(value, list)
        or not value
        or len(value) > 16
        or any(not isinstance(item, str) or not item or len(item) > 1_024 for item in value)
    ):
        raise ValueError("GitHub `gh_command` must be an argv of 1 through 16 strings")
    return tuple(value)
