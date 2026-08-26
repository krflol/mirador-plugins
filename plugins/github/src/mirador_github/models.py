"""Immutable GitHub pull-request values shared by API, state, and UI code."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

CheckState = Literal["passed", "failed", "running"]
RollupState = Literal["none", "pending", "failure", "success"]
ReviewState = Literal["none", "approved", "changes_requested", "review_required"]


@dataclass(frozen=True, slots=True)
class RepositoryChoice:
    name_with_owner: str
    is_private: bool = False
    is_archived: bool = False


@dataclass(frozen=True, slots=True)
class RepositoryCatalog:
    repositories: tuple[RepositoryChoice, ...] = ()
    total_count: int = 0


@dataclass(frozen=True, slots=True)
class Check:
    name: str
    state: CheckState

    @property
    def marker(self) -> str:
        return {"passed": "✓", "failed": "✕", "running": "◐"}[self.state]


@dataclass(frozen=True, slots=True)
class CheckSummary:
    checks: tuple[Check, ...] = ()
    rollup: RollupState | None = None
    reported_total: int | None = None

    @property
    def passed(self) -> int:
        return sum(check.state == "passed" for check in self.checks)

    @property
    def failed(self) -> int:
        return sum(check.state == "failed" for check in self.checks)

    @property
    def running(self) -> int:
        return sum(check.state == "running" for check in self.checks)

    @property
    def total(self) -> int:
        return max(len(self.checks), self.reported_total or 0)

    @property
    def truncated(self) -> bool:
        return self.total > len(self.checks)

    @property
    def state(self) -> RollupState:
        if self.rollup is not None:
            return self.rollup
        if not self.checks:
            return "none"
        if self.failed:
            return "failure"
        if self.running:
            return "pending"
        return "success"

    @property
    def label(self) -> str:
        if not self.total:
            return "—"
        marker = {"failure": "✕", "pending": "◐", "success": "✓"}[self.state]
        if self.truncated:
            return f"{marker} {self.total} checks"
        return f"{marker} {self.passed}/{self.total}"

    @property
    def detail(self) -> str:
        if not self.checks and not self.total:
            return "no checks reported"
        if not self.checks:
            return f"{self.total} checks · details unavailable"
        parts = []
        if self.failed:
            parts.append(f"{self.failed} failed")
        if self.passed:
            parts.append(f"{self.passed} passed")
        if self.running:
            parts.append(f"{self.running} running")
        if self.truncated:
            parts.append(f"{len(self.checks)} of {self.total} shown")
        return " · ".join(parts)


@dataclass(frozen=True, slots=True)
class PullRequest:
    number: int
    title: str
    url: str
    author: str
    is_draft: bool
    head_sha: str
    head_ref: str
    base_ref: str
    updated_at: str
    review: ReviewState
    checks: CheckSummary

    @property
    def state_label(self) -> str:
        return "draft" if self.is_draft else "open"

    @property
    def review_label(self) -> str:
        return {
            "none": "—",
            "approved": "approved",
            "changes_requested": "changes requested",
            "review_required": "review required",
        }[self.review]


@dataclass(frozen=True, slots=True)
class RepositorySnapshot:
    repository: str
    url: str
    pull_requests: tuple[PullRequest, ...]
    total_open: int | None = None

    @property
    def open_count(self) -> int:
        if self.total_open is None:
            return len(self.pull_requests)
        return max(len(self.pull_requests), self.total_open)
