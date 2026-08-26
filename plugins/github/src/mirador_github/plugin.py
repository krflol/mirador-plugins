"""Mirador-native GitHub pull-request dashboard."""

from __future__ import annotations

import os
import queue
import threading
import time
import unicodedata
import webbrowser
from collections.abc import Callable, Mapping, Sequence
from typing import Any, Protocol

from mirador_plugin_sdk import Binding, Frame, InputPolicy, KeyEvent, Line, Plugin, Span

from .api import ApiError, GitHubApi
from .auth import AuthError, token_from_gh
from .models import Check, PullRequest, RepositorySnapshot
from .settings import Settings, normalize_repository
from .state import SavedState, StateStore, completed_transitions, next_state

MAX_TOKEN_CHARACTERS = 4_096
MAX_REPOSITORY_CHARACTERS = 140
MAX_JOBS = 8


class GitHubClient(Protocol):
    def pull_requests(
        self,
        token: str,
        owner: str,
        name: str,
        *,
        limit: int = 20,
    ) -> RepositorySnapshot: ...


ApiFactory = Callable[[float], GitHubClient]
GhTokenProvider = Callable[[Sequence[str], float], str]
UrlOpener = Callable[[str], bool]
Clock = Callable[[], float]
Job = tuple[str, Callable[[], None]]


class GitHubPlugin(Plugin):
    title = "GitHub"
    refresh_ms = 250

    def __init__(
        self,
        *,
        api_factory: ApiFactory | None = None,
        gh_token_provider: GhTokenProvider = token_from_gh,
        url_opener: UrlOpener | None = None,
        environment: Mapping[str, str] | None = None,
        clock: Clock = time.monotonic,
    ) -> None:
        super().__init__()
        self._api_factory = api_factory or (lambda timeout: GitHubApi(timeout=timeout))
        self._gh_token_provider = gh_token_provider
        self._url_opener = url_opener or (lambda url: webbrowser.open(url, new=2))
        self._environment = os.environ if environment is None else environment
        self._clock = clock
        self._lock = threading.RLock()
        self._stop = threading.Event()
        self._jobs: queue.Queue[Job | None] = queue.Queue(maxsize=MAX_JOBS)
        self._job_tags: set[str] = set()
        self._worker: threading.Thread | None = None
        self._settings: Settings | None = None
        self._api: GitHubClient | None = None
        self._store: StateStore | None = None
        self._saved = SavedState()
        self._repository: str | None = None
        self._repository_entry = ""
        self._token: str | None = None
        self._token_entry = ""
        self._auth_source = ""
        self._phase = "starting"
        self._error: str | None = None
        self._notice: str | None = None
        self._snapshot_value: RepositorySnapshot | None = None
        self._selected = 0
        self._details = False
        self._columns = 80
        self._rows = 24
        self._last_attempt = 0.0

    def on_start(self, config: Mapping[str, Any], cwd: str) -> None:
        settings = Settings.from_config(config, cwd)
        self._settings = settings
        self._api = self._api_factory(settings.timeout_seconds)
        self._store = StateStore(settings.state_file)
        self._saved = self._store.load(settings.repository)
        self._repository = settings.repository or self._saved.repository or None
        self._worker = threading.Thread(
            target=self._worker_loop,
            name="mirador-github-worker",
            daemon=True,
        )
        self._worker.start()
        if self._repository is None:
            self._phase = "repository"
        else:
            self._begin_authentication()
        self._publish_frame()

    def on_resize(self, columns: int, rows: int) -> None:
        with self._lock:
            self._columns = columns
            self._rows = rows
            self._clamp_selection()
        self._publish_frame()

    def on_key(self, event: KeyEvent) -> None:
        with self._lock:
            phase = self._phase
        if phase == "repository":
            self._repository_key(event)
            return
        if phase == "login":
            self._login_key(event)
            return
        key = event.key
        if key in {"Up", "k"}:
            self._move_selection(-1)
        elif key in {"Down", "j"}:
            self._move_selection(1)
        elif key == "Enter":
            with self._lock:
                if self._pull_requests():
                    self._details = not self._details
        elif key == "Esc":
            with self._lock:
                self._details = False
        elif key == "r":
            self._queue_refresh()
        elif key == "o":
            self._queue_open()
        elif key == "c" and phase in {"ready", "error"}:
            with self._lock:
                settings = self._settings
            if settings is not None and settings.repository is None:
                self._show_repository_form()
        elif key == "a" and phase == "error":
            with self._lock:
                self._token = None
                self._token_entry = ""
                self._phase = "login"
                self._error = None
                self._notice = None
        self._publish_frame()

    def on_paste(self, text: str) -> None:
        with self._lock:
            if self._phase == "repository":
                self._repository_entry = _repository_text(self._repository_entry + text)
                self._error = None
            elif self._phase == "login":
                self._token_entry = _token_text(self._token_entry + text)
                self._error = None
            else:
                return
        self._publish_frame()

    def on_tick(self) -> None:
        with self._lock:
            settings = self._settings
            due = (
                settings is not None
                and self._repository is not None
                and self._token is not None
                and self._phase in {"ready", "error"}
                and "refresh" not in self._job_tags
                and self._clock() - self._last_attempt >= settings.refresh_seconds
            )
        if due:
            self._queue_refresh()
            self._publish_frame()

    def on_shutdown(self) -> None:
        self._stop.set()
        with self._lock:
            self._token = None
            self._token_entry = ""
            self._repository_entry = ""
        try:
            self._jobs.put_nowait(None)
        except queue.Full:
            pass
        worker = self._worker
        if worker is not None and worker is not threading.current_thread():
            worker.join(timeout=0.1)

    def _login_key(self, event: KeyEvent) -> None:
        submit = False
        choose_repository = False
        with self._lock:
            if self._phase != "login":
                return
            if event.key in {"Ctrl+r", "Ctrl+R"}:
                settings = self._settings
                choose_repository = settings is not None and settings.repository is None
            elif event.key == "Enter":
                if not self._token_entry:
                    self._error = "Paste a GitHub token first"
                else:
                    self._token = self._token_entry
                    self._token_entry = ""
                    self._auth_source = "in-panel token"
                    self._error = None
                    submit = True
            elif event.key == "Backspace":
                self._token_entry = self._token_entry[:-1]
                self._error = None
            elif event.key in {"Ctrl+u", "Ctrl+U", "Esc"}:
                self._token_entry = ""
                self._error = None
            elif event.text and not {"Ctrl", "Alt"}.intersection(event.modifiers):
                self._token_entry = _token_text(self._token_entry + event.text)
                self._error = None
        if choose_repository:
            self._show_repository_form()
            self._publish_frame()
            return
        if submit:
            self._queue_refresh()
        self._publish_frame()

    def _repository_key(self, event: KeyEvent) -> None:
        selected: str | None = None
        with self._lock:
            if self._phase != "repository":
                return
            if event.key == "Enter":
                try:
                    selected = normalize_repository(self._repository_entry)
                except ValueError as error:
                    self._error = str(error)
            elif event.key == "Backspace":
                self._repository_entry = self._repository_entry[:-1]
                self._error = None
            elif event.key in {"Ctrl+u", "Ctrl+U", "Esc"}:
                self._repository_entry = ""
                self._error = None
            elif event.text and not {"Ctrl", "Alt"}.intersection(event.modifiers):
                self._repository_entry = _repository_text(self._repository_entry + event.text)
                self._error = None
        if selected is not None:
            self._select_repository(selected)
        self._publish_frame()

    def _show_repository_form(self) -> None:
        with self._lock:
            if {"auth", "refresh"}.intersection(self._job_tags):
                return
            self._phase = "repository"
            self._repository_entry = self._repository or ""
            self._error = None
            self._notice = None

    def _select_repository(self, repository: str) -> None:
        with self._lock:
            changed = repository != self._repository
            self._repository = repository
            self._repository_entry = ""
            self._error = None
            self._notice = None
            if changed:
                self._saved = SavedState(repository=repository)
                self._snapshot_value = None
                self._selected = 0
                self._details = False
            saved = self._saved
            store = self._store
        if store is not None:
            try:
                store.save(saved)
            except (OSError, ValueError) as error:
                self.log(f"could not remember GitHub repository choice: {error}")
        self._begin_authentication()

    def _begin_authentication(self) -> None:
        settings = self._require_settings()
        with self._lock:
            if self._repository is None:
                self._phase = "repository"
                return
            if self._token is not None:
                self._phase = "starting"
                refresh = True
            else:
                token = settings.token(self._environment)
                if token:
                    self._token = token
                    self._auth_source = "environment"
                    self._phase = "starting"
                    refresh = True
                else:
                    refresh = False
                    if settings.use_gh_auth:
                        self._phase = "authenticating"
                        self._notice = "Checking GitHub CLI authentication…"
                    else:
                        self._phase = "login"
        if refresh:
            self._queue_refresh()
        elif settings.use_gh_auth:
            self._enqueue("auth", self._authenticate_with_gh)

    def _authenticate_with_gh(self) -> None:
        settings = self._require_settings()
        token = self._gh_token_provider(settings.gh_command, settings.timeout_seconds)
        with self._lock:
            self._token = token
            self._auth_source = "GitHub CLI"
            self._notice = None
        self._refresh_now()

    def _queue_refresh(self) -> bool:
        with self._lock:
            if self._phase == "repository":
                return False
            if self._repository is None:
                self._phase = "repository"
                return False
            if self._token is None:
                self._phase = "login"
                return False
            if "refresh" in self._job_tags or "auth" in self._job_tags:
                return False
            self._phase = "refreshing" if self._snapshot_value is not None else "loading"
            self._error = None
            self._notice = None
            self._last_attempt = self._clock()
        return self._enqueue("refresh", self._refresh_now)

    def _refresh_now(self) -> None:
        settings = self._require_settings()
        api = self._require_api()
        with self._lock:
            self._last_attempt = self._clock()
            token = self._token
            previous = self._saved
            repository = self._repository
        if token is None:
            raise ApiError("GitHub authentication is required", status=401)
        if repository is None:
            raise ApiError("Choose a GitHub repository first")
        owner, name = repository.split("/", 1)
        snapshot = api.pull_requests(
            token,
            owner,
            name,
            limit=settings.max_pull_requests,
        )
        saved = next_state(repository, snapshot.pull_requests)
        messages = completed_transitions(
            name,
            previous,
            snapshot.pull_requests,
            watch_checks=settings.watch_checks,
            watch_reviews=settings.watch_reviews,
        )
        state_error: OSError | ValueError | None = None
        store = self._store
        if store is not None:
            try:
                store.save(saved)
            except (OSError, ValueError) as error:
                state_error = error
        with self._lock:
            if self._repository != repository:
                return
            selected_number = self._selected_pull_request_number()
            self._snapshot_value = snapshot
            self._saved = saved
            self._phase = "ready"
            self._error = None
            self._notice = "Could not save transition state" if state_error is not None else None
            if selected_number is not None:
                self._selected = next(
                    (
                        index
                        for index, pull_request in enumerate(snapshot.pull_requests)
                        if pull_request.number == selected_number
                    ),
                    self._selected,
                )
            self._clamp_selection()
        if state_error is not None:
            self.log(f"could not save GitHub transition state: {state_error}")
        for message in messages:
            self.watch(message)

    def _queue_open(self) -> bool:
        with self._lock:
            pull_request = self._selected_pull_request()
            if pull_request is None or "open" in self._job_tags:
                return False
            self._notice = f"Opening #{pull_request.number}…"
            url = pull_request.url
            number = pull_request.number
        return self._enqueue("open", lambda: self._open_url(url, number))

    def _open_url(self, url: str, number: int) -> None:
        opened = self._url_opener(url)
        with self._lock:
            if opened:
                self._notice = f"Opened #{number} in your browser"
                self._error = None
            else:
                self._notice = None
                self._error = "The default browser did not accept the pull-request URL"

    def _enqueue(self, tag: str, action: Callable[[], None]) -> bool:
        with self._lock:
            if self._stop.is_set() or tag in self._job_tags:
                return False
            self._job_tags.add(tag)
        try:
            self._jobs.put_nowait((tag, action))
        except queue.Full:
            with self._lock:
                self._job_tags.discard(tag)
                self._error = "GitHub work queue is full"
                self._phase = "error"
            return False
        return True

    def _worker_loop(self) -> None:
        while not self._stop.is_set():
            job = self._jobs.get()
            if job is None:
                return
            tag, action = job
            try:
                action()
            except AuthError as error:
                with self._lock:
                    self._phase = "login"
                    self._error = str(error)
                    self._notice = None
            except ApiError as error:
                with self._lock:
                    self._error = str(error)
                    self._notice = None
                    if error.status == 401:
                        self._token = None
                        self._token_entry = ""
                        self._phase = "login"
                    elif tag != "open":
                        self._phase = "error"
            except (OSError, ValueError) as error:
                with self._lock:
                    self._error = _one_line(error, 512)
                    self._notice = None
                    if tag != "open":
                        self._phase = "error"
            except Exception as error:
                self.log(f"unexpected GitHub worker error: {type(error).__name__}")
                with self._lock:
                    self._error = "Unexpected GitHub plugin error"
                    self._notice = None
                    if tag != "open":
                        self._phase = "error"
            finally:
                with self._lock:
                    self._job_tags.discard(tag)
                self._publish_frame()

    def _publish_frame(self) -> None:
        self.publish(self._frame())

    def _frame(self) -> Frame:
        with self._lock:
            settings = self._settings
            phase = self._phase
            repository = self._repository
            repository_entry = self._repository_entry
            token_entry = self._token_entry
            error = self._error
            notice = self._notice
            snapshot = self._snapshot_value
            selected = self._selected
            details = self._details
            columns = self._columns
            rows = self._rows
            auth_source = self._auth_source
        if phase == "repository":
            return _repository_frame(
                repository_entry=repository_entry,
                error=error,
                columns=columns,
            )
        repository_label = repository or "choose repository"
        if phase in {"login", "authenticating"}:
            return _auth_frame(
                repository=repository_label,
                repository_mutable=settings is not None and settings.repository is None,
                token_entry=token_entry,
                authenticating=phase == "authenticating",
                error=error,
                columns=columns,
            )
        pull_requests = snapshot.pull_requests if snapshot is not None else ()
        selected = min(max(0, selected), max(0, len(pull_requests) - 1))
        lines: list[Line] = []
        if error:
            lines.append(Line.text(_fit(error, columns), fg="theme:error"))
        elif notice:
            lines.append(Line.text(_fit(notice, columns), fg="theme:muted"))
        if not pull_requests:
            if not error:
                message = (
                    "Loading open pull requests…"
                    if phase in {"loading", "refreshing", "starting"}
                    else "No open pull requests"
                )
                lines.append(Line.text(_fit(message, columns), fg="theme:muted"))
        elif details:
            lines.extend(_detail_lines(pull_requests[selected], columns, max(1, rows - len(lines))))
        else:
            lines.extend(
                _list_lines(
                    pull_requests,
                    selected,
                    columns,
                    max(1, rows - len(lines)),
                )
            )
        keys = ["r", "a"] if phase == "error" else ["r"]
        bindings: list[Binding] = [Binding("r", "refresh", not pull_requests)]
        if pull_requests:
            keys.extend(("Up", "Down", "j", "k", "Enter", "o"))
            bindings = [
                Binding("j / k", "select", True),
                Binding("Enter", "list" if details else "details"),
                Binding("r", "refresh"),
                Binding("o", "open"),
            ]
            if details:
                keys.append("Esc")
        if phase == "error":
            bindings.append(Binding("a", "sign in again"))
        if settings is not None and settings.repository is None:
            keys.append("c")
            bindings.append(Binding("c", "repository"))
        open_count = snapshot.open_count if snapshot is not None else len(pull_requests)
        counter = (
            f"{open_count} open"
            if phase == "ready"
            else f"refreshing · {open_count} open"
            if phase == "refreshing"
            else phase
        )
        if auth_source and phase == "ready" and not pull_requests:
            counter = f"0 open · {auth_source}"
        return Frame(
            title=f"GitHub · {repository_label}",
            counter=counter,
            lines=tuple(lines[: max(1, rows)]),
            bindings=tuple(bindings),
            input=InputPolicy(keys=tuple(keys)),
        )

    def _move_selection(self, amount: int) -> None:
        with self._lock:
            pull_requests = self._pull_requests()
            if pull_requests:
                self._selected = min(len(pull_requests) - 1, max(0, self._selected + amount))

    def _clamp_selection(self) -> None:
        self._selected = min(
            max(0, self._selected),
            max(0, len(self._pull_requests()) - 1),
        )

    def _pull_requests(self) -> tuple[PullRequest, ...]:
        return self._snapshot_value.pull_requests if self._snapshot_value is not None else ()

    def _selected_pull_request(self) -> PullRequest | None:
        pull_requests = self._pull_requests()
        return pull_requests[self._selected] if pull_requests else None

    def _selected_pull_request_number(self) -> int | None:
        selected = self._selected_pull_request()
        return selected.number if selected is not None else None

    def _require_settings(self) -> Settings:
        if self._settings is None:
            raise RuntimeError("GitHub plugin has not started")
        return self._settings

    def _require_api(self) -> GitHubClient:
        if self._api is None:
            raise RuntimeError("GitHub plugin has not started")
        return self._api


def _repository_frame(
    *,
    repository_entry: str,
    error: str | None,
    columns: int,
) -> Frame:
    lines = [
        Line.text("Choose a GitHub repository", fg="theme:label", bold=True),
        Line.text(
            _fit("Track one repository in this panel, written as owner/name.", columns),
            fg="theme:muted",
        ),
        Line.text(
            _fit("This non-secret choice is remembered by the plugin.", columns),
            fg="theme:muted",
        ),
        Line.text(""),
        Line.from_spans(
            Span("› Repository: ", fg="theme:accent", bold=True),
            Span(_fit(repository_entry or " ", max(1, columns - 14)), reversed=True),
        ),
    ]
    if error:
        lines.extend((Line.text(""), Line.text(_fit(error, columns), fg="theme:error")))
    return Frame(
        title="GitHub",
        counter="setup",
        lines=tuple(lines),
        bindings=(
            Binding("Enter", "track", True),
            Binding("Ctrl+U", "clear"),
        ),
        input=InputPolicy(capture=True, paste=True),
    )


def _auth_frame(
    *,
    repository: str,
    repository_mutable: bool,
    token_entry: str,
    authenticating: bool,
    error: str | None,
    columns: int,
) -> Frame:
    lines = [
        Line.text("Connect to GitHub", fg="theme:label", bold=True),
        Line.text(_fit(repository, columns), fg="theme:muted"),
        Line.text(
            _fit("The token remains in this plugin process and is never saved.", columns),
            fg="theme:muted",
        ),
        Line.text(""),
    ]
    if authenticating:
        lines.append(Line.text("Checking `gh auth token`…", fg="theme:accent", bold=True))
        input_policy = InputPolicy()
        bindings: tuple[Binding, ...] = ()
    else:
        shown = "•" * min(len(token_entry), max(1, columns - 10))
        if len(token_entry) > len(shown):
            shown = "…" + shown[1:]
        lines.extend(
            (
                Line.from_spans(
                    Span("› Token: ", fg="theme:accent", bold=True),
                    Span(shown or " ", reversed=True),
                ),
                Line.text(
                    _fit("Paste a fine-grained token, then press Enter.", columns),
                    fg="theme:muted",
                ),
            )
        )
        if error:
            lines.extend((Line.text(""), Line.text(_fit(error, columns), fg="theme:error")))
        input_policy = InputPolicy(capture=True, paste=True)
        bindings = (
            Binding("Enter", "connect", True),
            Binding("Ctrl+U", "clear"),
        )
        if repository_mutable:
            bindings += (Binding("Ctrl+R", "repository"),)
    return Frame(
        title=f"GitHub · {repository}",
        counter="authenticating" if authenticating else "login",
        lines=tuple(lines),
        bindings=bindings,
        input=input_policy,
    )


def _list_lines(
    pull_requests: tuple[PullRequest, ...],
    selected: int,
    columns: int,
    rows: int,
) -> list[Line]:
    detail_rows = 3
    viewport = max(1, rows - detail_rows - 1)
    start = min(max(0, selected - viewport + 1), max(0, len(pull_requests) - viewport))
    visible = pull_requests[start : start + viewport]
    lines = [_table_header(columns)]
    lines.extend(
        _table_line(item, selected=index == selected, columns=columns)
        for index, item in enumerate(visible, start=start)
    )
    chosen = pull_requests[selected]
    lines.extend(
        (
            Line.text(""),
            Line.text(_fit(f"#{chosen.number} {chosen.title}", columns), bold=True),
            Line.text(_fit(f"CI: {chosen.checks.detail}", columns), fg="theme:muted"),
        )
    )
    return lines[:rows]


def _detail_lines(pull_request: PullRequest, columns: int, rows: int) -> list[Line]:
    lines = [
        Line.text(_fit(f"#{pull_request.number} {pull_request.title}", columns), bold=True),
        Line.text(
            _fit(
                f"{pull_request.state_label} · {pull_request.review_label} · "
                f"{pull_request.checks.label}",
                columns,
            ),
            fg="theme:muted",
        ),
        Line.text(
            _fit(
                f"@{pull_request.author} · {pull_request.base_ref} ← {pull_request.head_ref}",
                columns,
            ),
            fg="theme:muted",
        ),
        Line.text(_fit(pull_request.url, columns), fg="theme:accent", underlined=True),
        Line.text(""),
        Line.text(
            _fit(f"CHECKS · {pull_request.checks.detail}", columns),
            fg="theme:label",
            bold=True,
        ),
    ]
    available = max(0, rows - len(lines))
    ordered = sorted(
        pull_request.checks.checks,
        key=lambda check: ({"failed": 0, "running": 1, "passed": 2}[check.state], check.name),
    )
    lines.extend(_check_line(check, columns) for check in ordered[:available])
    if not ordered and available:
        lines.append(Line.text("No checks reported", fg="theme:muted"))
    return lines[:rows]


def _table_header(columns: int) -> Line:
    if columns < 52:
        return Line.text(_fit("PR   STATE   CHECKS   REVIEW", columns), fg="theme:label", bold=True)
    return Line.from_spans(
        Span(_pad("PR", 7), fg="theme:label", bold=True),
        Span(_pad("STATE", 12), fg="theme:label", bold=True),
        Span(_pad("CHECKS", 13), fg="theme:label", bold=True),
        Span(_fit("REVIEW", max(0, columns - 32)), fg="theme:label", bold=True),
    )


def _table_line(pull_request: PullRequest, *, selected: bool, columns: int) -> Line:
    marker = "›" if selected else " "
    if columns < 52:
        return Line.text(
            _fit(
                f"{marker} #{pull_request.number} {pull_request.state_label} "
                f"{pull_request.checks.label} {pull_request.review_label}",
                columns,
            ),
            fg="theme:accent" if selected else "theme:text",
            bold=selected,
        )
    check_colour = {
        "success": "theme:success",
        "failure": "theme:error",
        "pending": "theme:warning",
        "none": "theme:muted",
    }[pull_request.checks.state]
    review_colour = {
        "approved": "theme:success",
        "changes_requested": "theme:error",
        "review_required": "theme:warning",
        "none": "theme:muted",
    }[pull_request.review]
    return Line.from_spans(
        Span(
            _pad(f"{marker} #{pull_request.number}", 7),
            fg="theme:accent" if selected else "theme:text",
            bold=selected,
        ),
        Span(_pad(pull_request.state_label, 12), fg="theme:muted"),
        Span(_pad(pull_request.checks.label, 13), fg=check_colour),
        Span(_fit(pull_request.review_label, max(0, columns - 32)), fg=review_colour),
    )


def _check_line(check: Check, columns: int) -> Line:
    colour = {
        "passed": "theme:success",
        "failed": "theme:error",
        "running": "theme:warning",
    }[check.state]
    return Line.from_spans(
        Span(f"{check.marker} ", fg=colour, bold=True),
        Span(_fit(check.name, max(0, columns - 2)), fg="theme:text"),
    )


def _token_text(value: str) -> str:
    return "".join(
        character
        for character in value
        if not character.isspace() and unicodedata.category(character) != "Cc"
    )[:MAX_TOKEN_CHARACTERS]


def _repository_text(value: str) -> str:
    return "".join(
        character
        for character in value
        if not character.isspace() and unicodedata.category(character) != "Cc"
    )[:MAX_REPOSITORY_CHARACTERS]


def _one_line(value: object, limit: int) -> str:
    cleaned = "".join(
        " " if unicodedata.category(character) == "Cc" else character for character in str(value)
    )
    return " ".join(cleaned.split())[:limit]


def _fit(text: str, width: int) -> str:
    if width <= 0:
        return ""
    if len(text) <= width:
        return text
    if width == 1:
        return text[:1]
    return text[: width - 1] + "…"


def _pad(text: str, width: int) -> str:
    return _fit(text, width).ljust(max(0, width))
