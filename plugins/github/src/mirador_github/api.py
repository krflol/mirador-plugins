"""Bounded GraphQL client for repository discovery and open pull requests."""

from __future__ import annotations

import json
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Mapping
from typing import Any, cast

from .models import (
    Check,
    CheckState,
    CheckSummary,
    PullRequest,
    RepositoryCatalog,
    RepositoryChoice,
    RepositorySnapshot,
    ReviewState,
    RollupState,
)
from .settings import normalize_repository

GRAPHQL_URL = "https://api.github.com/graphql"
USER_AGENT = "mirador-github/0.1.0"
MAX_RESPONSE_BYTES = 4 * 1024 * 1024
MAX_ERROR_BYTES = 16 * 1024
MAX_CHECKS_PER_PULL_REQUEST = 100
MAX_REPOSITORIES = 100

REPOSITORY_QUERY = """
query MiradorRepositories($limit: Int!) {
  viewer {
    repositories(
      first: $limit
      orderBy: {field: UPDATED_AT, direction: DESC}
    ) {
      totalCount
      nodes {
        nameWithOwner
        isPrivate
        isArchived
      }
    }
  }
}
""".strip()

PULL_REQUEST_QUERY = """
query MiradorPullRequests($owner: String!, $name: String!, $limit: Int!) {
  repository(owner: $owner, name: $name) {
    nameWithOwner
    url
    pullRequests(
      first: $limit
      states: OPEN
      orderBy: {field: UPDATED_AT, direction: DESC}
    ) {
      totalCount
      nodes {
        number
        title
        url
        author { login }
        isDraft
        headRefOid
        headRefName
        baseRefName
        updatedAt
        reviewDecision
        statusCheckRollup {
          state
          contexts(first: 100) {
            totalCount
            nodes {
              __typename
              ... on CheckRun {
                name
                status
                conclusion
              }
              ... on StatusContext {
                context
                state
              }
            }
          }
        }
      }
    }
  }
}
""".strip()


class ApiError(RuntimeError):
    """A bounded GitHub transport, authentication, or response error."""

    def __init__(self, message: str, *, status: int | None = None) -> None:
        super().__init__(message)
        self.status = status


class GitHubApi:
    def __init__(self, *, timeout: float = 15.0) -> None:
        self.timeout = min(60.0, max(1.0, timeout))

    def pull_requests(
        self,
        token: str,
        owner: str,
        name: str,
        *,
        limit: int = 20,
    ) -> RepositorySnapshot:
        bounded_limit = min(50, max(1, limit))
        value = self._request(
            token,
            query=PULL_REQUEST_QUERY,
            variables={"owner": owner, "name": name, "limit": bounded_limit},
        )
        return parse_snapshot(value, f"{owner}/{name}", limit=bounded_limit)

    def repositories(self, token: str, *, limit: int = MAX_REPOSITORIES) -> RepositoryCatalog:
        bounded_limit = min(MAX_REPOSITORIES, max(1, limit))
        value = self._request(
            token,
            query=REPOSITORY_QUERY,
            variables={"limit": bounded_limit},
        )
        return parse_repository_catalog(value, limit=bounded_limit)

    def _request(
        self,
        token: str,
        *,
        query: str,
        variables: Mapping[str, Any],
    ) -> Any:
        if not token or any(character.isspace() for character in token):
            raise ApiError("GitHub token is empty or malformed", status=401)
        body = json.dumps(
            {"query": query, "variables": dict(variables)},
            ensure_ascii=False,
            separators=(",", ":"),
        ).encode("utf-8")
        request = urllib.request.Request(
            GRAPHQL_URL,
            data=body,
            headers={
                "Accept": "application/vnd.github+json",
                "Content-Type": "application/json; charset=utf-8",
                "User-Agent": USER_AGENT,
            },
            method="POST",
        )
        # urllib deliberately omits unredirected headers from a redirected
        # request. GitHub does not normally redirect this endpoint; if it ever
        # does, the bearer credential must not follow it to another origin.
        request.add_unredirected_header("Authorization", f"Bearer {token}")
        try:
            with urllib.request.urlopen(request, timeout=self.timeout) as response:  # noqa: S310
                declared = response.headers.get("Content-Length")
                if declared and declared.isdigit() and int(declared) > MAX_RESPONSE_BYTES:
                    raise ApiError("GitHub response exceeded the 4 MiB limit")
                encoded = response.read(MAX_RESPONSE_BYTES + 1)
        except urllib.error.HTTPError as error:
            encoded = error.read(MAX_ERROR_BYTES + 1)
            message = _http_error(error.code, encoded)
            raise ApiError(message, status=error.code) from None
        except (urllib.error.URLError, TimeoutError, OSError) as error:
            reason = getattr(error, "reason", error)
            raise ApiError(f"could not reach GitHub: {_one_line(reason, 256)}") from None
        if len(encoded) > MAX_RESPONSE_BYTES:
            raise ApiError("GitHub response exceeded the 4 MiB limit")
        try:
            return json.loads(encoded.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            raise ApiError("GitHub returned invalid JSON") from None


def parse_repository_catalog(value: Any, *, limit: int = MAX_REPOSITORIES) -> RepositoryCatalog:
    if not isinstance(value, dict):
        raise ApiError("GitHub returned an invalid GraphQL response")
    errors = value.get("errors")
    if isinstance(errors, list) and errors:
        first = errors[0]
        message = first.get("message") if isinstance(first, dict) else first
        raise ApiError(f"GitHub GraphQL error: {_one_line(message, 512)}")
    data = value.get("data")
    viewer = data.get("viewer") if isinstance(data, dict) else None
    connection = viewer.get("repositories") if isinstance(viewer, dict) else None
    if not isinstance(connection, dict):
        raise ApiError("GitHub returned an invalid repository list")
    nodes = connection.get("nodes")
    if not isinstance(nodes, list):
        raise ApiError("GitHub returned an invalid repository list")
    repositories: list[RepositoryChoice] = []
    seen: set[str] = set()
    for node in nodes[: min(MAX_REPOSITORIES, max(1, limit))]:
        if not isinstance(node, dict):
            continue
        try:
            name = normalize_repository(node.get("nameWithOwner"))
        except ValueError:
            continue
        folded = name.casefold()
        if folded in seen:
            continue
        seen.add(folded)
        repositories.append(
            RepositoryChoice(
                name_with_owner=name,
                is_private=node.get("isPrivate") is True,
                is_archived=node.get("isArchived") is True,
            )
        )
    total_count = connection.get("totalCount")
    if (
        isinstance(total_count, bool)
        or not isinstance(total_count, int)
        or total_count < len(repositories)
    ):
        total_count = len(repositories)
    return RepositoryCatalog(tuple(repositories), total_count)


def parse_snapshot(value: Any, repository: str, *, limit: int = 20) -> RepositorySnapshot:
    if not isinstance(value, dict):
        raise ApiError("GitHub returned an invalid GraphQL response")
    errors = value.get("errors")
    if isinstance(errors, list) and errors:
        first = errors[0]
        message = first.get("message") if isinstance(first, dict) else first
        raise ApiError(f"GitHub GraphQL error: {_one_line(message, 512)}")
    data = value.get("data")
    repo = data.get("repository") if isinstance(data, dict) else None
    if repo is None:
        raise ApiError(f"GitHub repository {repository} was not found or is not accessible")
    if not isinstance(repo, dict):
        raise ApiError("GitHub returned an invalid repository object")
    name_with_owner = _text(repo.get("nameWithOwner"), 256) or repository
    repository_url = _github_url(repo.get("url"), f"https://github.com/{repository}")
    connection = repo.get("pullRequests")
    if not isinstance(connection, dict):
        raise ApiError("GitHub returned an invalid pull-request list")
    nodes = connection.get("nodes")
    if not isinstance(nodes, list):
        raise ApiError("GitHub returned an invalid pull-request list")
    pull_requests: list[PullRequest] = []
    for node in nodes[: min(50, max(1, limit))]:
        pull_request = _pull_request(node, repository_url)
        if pull_request is not None:
            pull_requests.append(pull_request)
    total_count = connection.get("totalCount")
    if (
        isinstance(total_count, bool)
        or not isinstance(total_count, int)
        or total_count < len(pull_requests)
    ):
        total_count = len(pull_requests)
    return RepositorySnapshot(
        name_with_owner,
        repository_url,
        tuple(pull_requests),
        total_open=total_count,
    )


def _pull_request(value: Any, repository_url: str) -> PullRequest | None:
    if not isinstance(value, dict):
        return None
    number = value.get("number")
    if isinstance(number, bool) or not isinstance(number, int) or number <= 0:
        return None
    author = value.get("author")
    author_name = _text(author.get("login"), 128) if isinstance(author, dict) else ""
    review = _review_state(value.get("reviewDecision"))
    return PullRequest(
        number=number,
        title=_text(value.get("title"), 512) or "Untitled pull request",
        url=_github_url(value.get("url"), f"{repository_url}/pull/{number}"),
        author=author_name or "unknown",
        is_draft=value.get("isDraft") is True,
        head_sha=_text(value.get("headRefOid"), 128),
        head_ref=_text(value.get("headRefName"), 256),
        base_ref=_text(value.get("baseRefName"), 256),
        updated_at=_text(value.get("updatedAt"), 128),
        review=review,
        checks=_check_summary(value.get("statusCheckRollup")),
    )


def _check_summary(rollup: Any) -> CheckSummary:
    if not isinstance(rollup, dict):
        return CheckSummary()
    contexts = rollup.get("contexts")
    nodes = contexts.get("nodes") if isinstance(contexts, dict) else None
    if not isinstance(nodes, list):
        return CheckSummary(rollup=_rollup_state(rollup.get("state")))
    checks: list[Check] = []
    for value in nodes[:MAX_CHECKS_PER_PULL_REQUEST]:
        check = _check(value)
        if check is not None:
            checks.append(check)
    total = contexts.get("totalCount") if isinstance(contexts, dict) else None
    if isinstance(total, bool) or not isinstance(total, int) or total < len(checks):
        total = len(checks)
    return CheckSummary(tuple(checks), _rollup_state(rollup.get("state")), total)


def _check(value: Any) -> Check | None:
    if not isinstance(value, dict):
        return None
    kind = value.get("__typename")
    if kind == "CheckRun":
        name = _text(value.get("name"), 256) or "check"
        status = _text(value.get("status"), 64).upper()
        conclusion = _text(value.get("conclusion"), 64).upper()
        if status != "COMPLETED":
            state: CheckState = "running"
        elif conclusion in {"SUCCESS", "NEUTRAL", "SKIPPED"}:
            state = "passed"
        else:
            state = "failed"
        return Check(name, state)
    if kind == "StatusContext":
        name = _text(value.get("context"), 256) or "status"
        status_state = _text(value.get("state"), 64).upper()
        state = cast(
            CheckState,
            "passed"
            if status_state == "SUCCESS"
            else "running"
            if status_state in {"PENDING", "EXPECTED"}
            else "failed",
        )
        return Check(name, state)
    return None


def _review_state(value: Any) -> ReviewState:
    if not isinstance(value, str):
        return "none"
    return cast(
        ReviewState,
        {
            "APPROVED": "approved",
            "CHANGES_REQUESTED": "changes_requested",
            "REVIEW_REQUIRED": "review_required",
        }.get(value, "none"),
    )


def _rollup_state(value: Any) -> RollupState | None:
    if not isinstance(value, str):
        return None
    return cast(
        RollupState | None,
        {
            "SUCCESS": "success",
            "FAILURE": "failure",
            "ERROR": "failure",
            "PENDING": "pending",
            "EXPECTED": "pending",
        }.get(value),
    )


def _http_error(status: int, encoded: bytes) -> str:
    if status == 401:
        return "GitHub rejected the token; sign in again"
    detail = ""
    try:
        value = json.loads(encoded.decode("utf-8"))
        if isinstance(value, dict):
            detail = _text(value.get("message"), 256)
    except (UnicodeDecodeError, json.JSONDecodeError):
        pass
    if status == 403:
        return f"GitHub denied the request: {detail or 'check token permissions or rate limits'}"
    return detail or f"GitHub returned HTTP {status}"


def _github_url(value: Any, fallback: str) -> str:
    selected = value if isinstance(value, str) else ""
    try:
        parsed = urllib.parse.urlsplit(selected)
        port = parsed.port
    except ValueError:
        return fallback[:2_048]
    if (
        parsed.scheme == "https"
        and parsed.hostname == "github.com"
        and parsed.username is None
        and parsed.password is None
        and port in {None, 443}
    ):
        return selected[:2_048]
    return fallback[:2_048]


def _text(value: Any, limit: int) -> str:
    if not isinstance(value, str):
        return ""
    return _one_line(value, limit)


def _one_line(value: object, limit: int) -> str:
    text = str(value)
    cleaned = "".join(
        " " if unicodedata.category(character) == "Cc" else character for character in text
    )
    selected = " ".join(cleaned.split())
    return selected[:limit]
