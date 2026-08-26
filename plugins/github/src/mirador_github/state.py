"""Bounded non-secret outcome state used to detect completed transitions."""

from __future__ import annotations

import json
import os
import tempfile
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .models import PullRequest, ReviewState, RollupState
from .settings import normalize_repository

STATE_VERSION = 1
MAX_STATE_BYTES = 64 * 1024
MAX_OUTCOMES = 50
MAX_WATCH_EVENTS = 16
_CHECK_STATES = {"none", "pending", "failure", "success"}
_REVIEW_STATES = {"none", "approved", "changes_requested", "review_required"}


@dataclass(frozen=True, slots=True)
class Outcome:
    number: int
    head_sha: str
    checks: RollupState
    review: ReviewState

    @classmethod
    def from_pull_request(cls, pull_request: PullRequest) -> Outcome:
        return cls(
            number=pull_request.number,
            head_sha=pull_request.head_sha,
            checks=pull_request.checks.state,
            review=pull_request.review,
        )


@dataclass(frozen=True, slots=True)
class SavedState:
    repository: str = ""
    initialized: bool = False
    outcomes: tuple[Outcome, ...] = ()


class StateStore:
    def __init__(self, path: Path) -> None:
        self.path = path
        self._lock = threading.Lock()

    def load(self, repository: str | None = None) -> SavedState:
        with self._lock:
            try:
                with self.path.open("rb") as stream:
                    encoded = stream.read(MAX_STATE_BYTES + 1)
                if len(encoded) > MAX_STATE_BYTES:
                    return SavedState(repository=repository or "")
                value = json.loads(encoded.decode("utf-8"))
            except (FileNotFoundError, OSError, UnicodeError, json.JSONDecodeError):
                return SavedState(repository=repository or "")
        return _parse_state(value, repository)

    def save(self, state: SavedState) -> None:
        value = {
            "version": STATE_VERSION,
            "repository": state.repository,
            "initialized": state.initialized,
            "outcomes": [
                {
                    "number": outcome.number,
                    "head_sha": outcome.head_sha,
                    "checks": outcome.checks,
                    "review": outcome.review,
                }
                for outcome in state.outcomes[:MAX_OUTCOMES]
            ],
        }
        encoded = json.dumps(value, ensure_ascii=False, indent=2) + "\n"
        if len(encoded.encode("utf-8")) > MAX_STATE_BYTES:
            raise ValueError("GitHub state exceeded its 64 KiB limit")
        with self._lock:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            descriptor, temporary = tempfile.mkstemp(
                prefix=f".{self.path.name}.", suffix=".tmp", dir=self.path.parent, text=True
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


def next_state(repository: str, pull_requests: tuple[PullRequest, ...]) -> SavedState:
    return SavedState(
        repository=repository,
        initialized=True,
        outcomes=tuple(Outcome.from_pull_request(item) for item in pull_requests[:MAX_OUTCOMES]),
    )


def completed_transitions(
    repository_name: str,
    previous: SavedState,
    pull_requests: tuple[PullRequest, ...],
    *,
    watch_checks: bool,
    watch_reviews: bool,
) -> tuple[str, ...]:
    if not previous.initialized:
        return ()
    old = {outcome.number: outcome for outcome in previous.outcomes}
    messages: list[str] = []
    for pull_request in pull_requests:
        prior = old.get(pull_request.number)
        if prior is None:
            continue
        if (
            watch_checks
            and pull_request.checks.state == "success"
            and (prior.checks != "success" or prior.head_sha != pull_request.head_sha)
            and len(messages) < MAX_WATCH_EVENTS
        ):
            messages.append(f"{repository_name} #{pull_request.number}: CI passed")
        if (
            watch_reviews
            and pull_request.review == "approved"
            and prior.review != "approved"
            and len(messages) < MAX_WATCH_EVENTS
        ):
            messages.append(f"{repository_name} #{pull_request.number}: review approved")
        if len(messages) >= MAX_WATCH_EVENTS:
            break
    return tuple(messages)


def _parse_state(value: Any, repository: str | None) -> SavedState:
    fallback = repository or ""
    if (
        not isinstance(value, dict)
        or value.get("version") != STATE_VERSION
        or not isinstance(value.get("initialized"), bool)
        or not isinstance(value.get("outcomes", []), list)
    ):
        return SavedState(repository=fallback)
    try:
        saved_repository = normalize_repository(value.get("repository"))
    except ValueError:
        return SavedState(repository=fallback)
    if repository is not None and saved_repository != repository:
        return SavedState(repository=repository)
    outcomes: list[Outcome] = []
    for item in value.get("outcomes", [])[:MAX_OUTCOMES]:
        if not isinstance(item, dict):
            continue
        number = item.get("number")
        head_sha = item.get("head_sha")
        checks = item.get("checks")
        review = item.get("review")
        if (
            isinstance(number, int)
            and not isinstance(number, bool)
            and number > 0
            and isinstance(head_sha, str)
            and len(head_sha) <= 128
            and checks in _CHECK_STATES
            and review in _REVIEW_STATES
        ):
            outcomes.append(Outcome(number, head_sha, checks, review))
    return SavedState(saved_repository, value["initialized"], tuple(outcomes))
