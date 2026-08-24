"""An off-core but Mirador-native Audiobookshelf client panel."""

from __future__ import annotations

import os
import queue
import threading
import time
import unicodedata
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Protocol

from mirador_plugin_sdk import Binding, Frame, InputPolicy, KeyEvent, Line, MouseEvent, Plugin, Span

from .api import ApiError, AudiobookshelfApi
from .models import Book, Chapter, Library, PlaySession
from .mpv import MpvPlayer, Playback, PlayerCallback, PlayerError, PlayerTrack
from .settings import Settings
from .state import PendingProgress, SavedState, StateStore


class Player(Protocol):
    def snapshot(self) -> Playback: ...

    def load(
        self,
        tracks: Sequence[PlayerTrack],
        *,
        position: float,
        duration: float,
        speed: float,
    ) -> None: ...

    def toggle(self) -> None: ...

    def seek(self, position: float) -> None: ...

    def set_speed(self, speed: float) -> None: ...

    def stop(self) -> None: ...

    def shutdown(self) -> None: ...


ApiFactory = Callable[[str, float], AudiobookshelfApi]
PlayerFactory = Callable[[PlayerCallback, tuple[str, ...]], Player]
Job = tuple[str, Callable[[], None]]


@dataclass(frozen=True, slots=True)
class ActiveBook:
    session: PlaySession


class AudiobookshelfPlugin(Plugin):
    title = "Audiobookshelf"
    refresh_ms = 250

    def __init__(
        self,
        *,
        api_factory: ApiFactory | None = None,
        player_factory: PlayerFactory | None = None,
        environment: Mapping[str, str] | None = None,
    ) -> None:
        super().__init__()
        self._api_factory = api_factory or (
            lambda server, timeout: AudiobookshelfApi(server, timeout=timeout)
        )
        self._player_factory = player_factory or (
            lambda callback, command: MpvPlayer(callback, command=command)
        )
        self._environment = os.environ if environment is None else environment
        self._lock = threading.RLock()
        self._stop = threading.Event()
        self._dirty = threading.Event()
        self._jobs: queue.Queue[Job | None] = queue.Queue(maxsize=32)
        self._job_tags: set[str] = set()
        self._worker: threading.Thread | None = None
        self._publisher: threading.Thread | None = None
        self._settings: Settings | None = None
        self._state_store: StateStore | None = None
        self._saved = SavedState()
        self._api: AudiobookshelfApi | None = None
        self._player: Player | None = None
        self._token: str | None = None
        self._phase = "starting"
        self._error: str | None = None
        self._notice: str | None = None
        self._libraries: tuple[Library, ...] = ()
        self._library_index = 0
        self._books: tuple[Book, ...] = ()
        self._selected = 0
        self._query = ""
        self._searching = False
        self._query_before_search = ""
        self._login_field = "username"
        self._login_username = ""
        self._login_password = ""
        self._columns = 80
        self._rows = 24
        self._active: ActiveBook | None = None
        self._playback = Playback()
        self._sleep_minutes: int | None = None
        self._sleep_deadline: float | None = None
        self._last_catalog_refresh = 0.0
        self._last_sync_position = 0.0
        self._last_sync_at = time.monotonic()
        self._progress_latest: tuple[str | None, PendingProgress, bool] | None = None

    def on_start(self, config: Mapping[str, Any], cwd: str) -> None:
        self._settings = Settings.from_config(config, cwd)
        self._state_store = StateStore(self._settings.state_file)
        self._saved = self._state_store.load()
        self._playback = Playback(speed=self._saved.speed)
        self._api = self._api_factory(
            self._settings.server,
            self._settings.timeout_seconds,
        )
        self._player = self._player_factory(
            self._on_player,
            self._settings.mpv_command,
        )
        self._worker = threading.Thread(
            target=self._worker_loop,
            name="mirador-audiobookshelf-api",
            daemon=True,
        )
        self._publisher = threading.Thread(
            target=self._publish_loop,
            name="mirador-audiobookshelf-render",
            daemon=True,
        )
        self._worker.start()
        self._publisher.start()
        token = self._settings.token(self._environment)
        if token:
            self._enqueue("catalog", lambda: self._bootstrap(token, None))
        else:
            with self._lock:
                self._phase = "login"
        self._request_frame()

    def on_resize(self, columns: int, rows: int) -> None:
        with self._lock:
            self._columns = columns
            self._rows = rows
            self._clamp_selection()
        self._request_frame()

    def on_key(self, event: KeyEvent) -> None:
        with self._lock:
            searching = self._searching
            phase = self._phase
        if phase in {"login", "authenticating"}:
            self._login_key(event)
            return
        if searching:
            self._search_key(event)
            return

        if event.key == "/":
            with self._lock:
                self._searching = True
                self._query_before_search = self._query
            self._request_frame()
        elif event.key in {"Up", "k"}:
            self._move_selection(-1)
        elif event.key in {"Down", "j"}:
            self._move_selection(1)
        elif event.key == "PageUp":
            self._move_selection(-max(1, self._rows - 8))
        elif event.key == "PageDown":
            self._move_selection(max(1, self._rows - 8))
        elif event.key in {"Home", "g"}:
            self._select_edge(first=True)
        elif event.key in {"End", "G"}:
            self._select_edge(first=False)
        elif event.key == "Enter":
            self._play_selected()
        elif event.key == "Space":
            self._player_action("toggle")
        elif event.key == "Left":
            self._seek_by(-10.0)
        elif event.key == "Right":
            self._seek_by(30.0)
        elif event.key == "p":
            self._seek_chapter(next_chapter=False)
        elif event.key == "n":
            self._seek_chapter(next_chapter=True)
        elif event.key in {"+", "="}:
            self._change_speed(0.1)
        elif event.key == "-":
            self._change_speed(-0.1)
        elif event.key == "s":
            self._stop_playback()
        elif event.key == "z":
            self._cycle_sleep_timer()
        elif event.key == "r":
            self._refresh()
        elif event.key == "[":
            self._switch_library(-1)
        elif event.key == "]":
            self._switch_library(1)
        elif event.key == "Esc":
            with self._lock:
                if not self._query:
                    return
                self._query = ""
                self._selected = 0
            self._request_frame()

    def on_paste(self, text: str) -> None:
        with self._lock:
            if self._phase == "login":
                if self._login_field == "username":
                    self._login_username = _credential_text(
                        self._login_username + text,
                        limit=128,
                    )
                else:
                    self._login_password = _credential_text(
                        self._login_password + text,
                        limit=1_024,
                    )
                self._error = None
                self._request_frame()
                return
            if not self._searching:
                return
            self._query = _search_text(self._query + text)
            self._selected = 0
        self._request_frame()

    def on_mouse(self, event: MouseEvent) -> None:
        if event.kind == "scroll_up":
            self._move_selection(-1)
        elif event.kind == "scroll_down":
            self._move_selection(1)

    def on_tick(self) -> None:
        now = time.monotonic()
        with self._lock:
            settings = self._settings
            phase = self._phase
            playback = self._playback
            active = self._active
            sleep_deadline = self._sleep_deadline
            due_refresh = (
                settings is not None
                and phase == "ready"
                and now - self._last_catalog_refresh >= settings.refresh_seconds
            )
            due_progress = (
                active is not None
                and playback.playing
                and (
                    abs(playback.position - self._last_sync_position) >= 15.0
                    or now - self._last_sync_at >= 15.0
                )
            )
        if sleep_deadline is not None and now >= sleep_deadline:
            with self._lock:
                self._sleep_deadline = None
                self._sleep_minutes = None
                should_pause = self._playback.playing
            if should_pause:
                self._player_action("toggle")
            with self._lock:
                self._notice = "Sleep timer paused playback"
        if due_progress:
            self._queue_progress(close=False)
        if due_refresh:
            self._refresh(quiet=True)
        if playback.active:
            self._request_frame()

    def on_shutdown(self) -> None:
        with self._lock:
            active = self._active
            playback = self._playback
        if active is not None:
            self._remember_progress(
                active.session,
                playback,
                finished=_is_finished(active.session, playback),
            )
        player = self._player
        if player is not None:
            player.shutdown()
        self._stop.set()
        self._dirty.set()
        try:
            self._jobs.put_nowait(None)
        except queue.Full:
            pass

    def _bootstrap(self, token: str, default_library: str | None) -> None:
        settings, api = self._requirements()
        libraries = api.libraries(token)
        if not libraries:
            raise ApiError("Audiobookshelf returned no audiobook libraries")
        preferred = (
            settings.preferred_library_id or self._saved.selected_library_id or default_library
        )
        index = next(
            (position for position, library in enumerate(libraries) if library.id == preferred),
            0,
        )
        books = api.books(token, libraries[index].id, limit=settings.catalog_limit)
        with self._lock:
            self._token = token
            self._libraries = libraries
            self._library_index = index
            self._books = _ordered_books(books)
            self._selected = 0
            self._phase = "ready"
            self._login_password = ""
            self._error = None
            self._notice = None
            self._last_catalog_refresh = time.monotonic()
            self._clamp_selection()
        pending = self._saved.pending
        if pending is not None and pending.server == settings.server:
            try:
                api.save_progress(
                    token,
                    session_id=None,
                    item_id=pending.item_id,
                    current_time=pending.current_time,
                    duration=pending.duration,
                    finished=pending.finished,
                )
            except ApiError:
                with self._lock:
                    self._notice = "Saved listening progress is waiting to sync"
            else:
                self._save_state(pending=None)

    def _authenticate(self, username: str, password: str) -> None:
        _, api = self._requirements()
        login = api.login(username, password)
        self._bootstrap(login.token, login.default_library_id)

    def _refresh(self, *, quiet: bool = False) -> None:
        with self._lock:
            if not quiet:
                self._notice = "Refreshing catalog…"
            token = self._token
            libraries = self._libraries
            index = self._library_index
        if token is None or not libraries:
            with self._lock:
                self._phase = "login"
                self._login_field = "username" if not self._login_username else "password"
        else:
            library_id = libraries[index].id
            self._enqueue("catalog", lambda: self._load_library(library_id))
        self._request_frame()

    def _switch_library(self, amount: int) -> None:
        with self._lock:
            if len(self._libraries) < 2 or "catalog" in self._job_tags:
                return
            self._library_index = (self._library_index + amount) % len(self._libraries)
            library_id = self._libraries[self._library_index].id
            self._books = ()
            self._selected = 0
            self._notice = "Loading library…"
        self._enqueue("catalog", lambda: self._load_library(library_id))
        self._request_frame()

    def _load_library(self, library_id: str) -> None:
        settings, api = self._requirements()
        token = self._require_token()
        books = api.books(token, library_id, limit=settings.catalog_limit)
        with self._lock:
            current = next(
                (
                    position
                    for position, library in enumerate(self._libraries)
                    if library.id == library_id
                ),
                self._library_index,
            )
            self._library_index = current
            self._books = _ordered_books(books)
            self._selected = 0
            self._error = None
            self._notice = None
            self._phase = "ready"
            self._last_catalog_refresh = time.monotonic()
            self._clamp_selection()
        self._save_state(pending=self._saved.pending)

    def _play_selected(self) -> None:
        with self._lock:
            books = self._visible_books()
            if not books:
                return
            book = books[self._selected]
            self._notice = f"Preparing {book.title}…"
        self._enqueue("play", lambda: self._play_book(book))
        self._request_frame()

    def _play_book(self, book: Book) -> None:
        _, api = self._requirements()
        token = self._require_token()
        with self._lock:
            previous = self._active
            previous_playback = self._playback
        if previous is not None:
            self._sync_now(
                previous.session,
                previous_playback,
                close=True,
                finished=_is_finished(previous.session, previous_playback),
            )
        session = api.play(token, book.id)
        tracks = tuple(
            PlayerTrack(
                url=api.stream_url(token, track.content_url),
                start_offset=track.start_offset,
                duration=track.duration,
                title=track.title,
            )
            for track in session.tracks
        )
        player = self._require_player()
        with self._lock:
            self._active = ActiveBook(session)
            speed = self._saved.speed
            self._notice = None
            self._error = None
            self._last_sync_position = session.current_time
            self._last_sync_at = time.monotonic()
        try:
            player.load(
                tracks,
                position=session.current_time,
                duration=session.duration,
                speed=speed,
            )
        except Exception:
            with self._lock:
                self._active = None
            raise
        with self._lock:
            self._playback = player.snapshot()

    def _stop_playback(self) -> None:
        with self._lock:
            active = self._active
            playback = self._playback
            self._active = None
            self._sleep_deadline = None
            self._sleep_minutes = None
        if active is not None:
            self._queue_progress(
                close=True,
                finished=_is_finished(active.session, playback),
                active=active,
                playback=playback,
            )
        player = self._player
        if player is not None:
            try:
                player.stop()
            except PlayerError as error:
                self._set_error(error)

    def _player_action(self, action: str) -> None:
        player = self._player
        if player is None:
            return
        with self._lock:
            active = self._active is not None
        if not active:
            return
        try:
            if action == "toggle":
                player.toggle()
        except PlayerError as error:
            self._set_error(error)

    def _seek_by(self, amount: float) -> None:
        with self._lock:
            target = self._playback.position + amount
        self._seek_to(target)

    def _seek_to(self, target: float) -> None:
        player = self._player
        with self._lock:
            if self._active is None or player is None:
                return
        try:
            player.seek(target)
        except PlayerError as error:
            self._set_error(error)

    def _seek_chapter(self, *, next_chapter: bool) -> None:
        with self._lock:
            active = self._active
            position = self._playback.position
        if active is None or not active.session.chapters:
            return
        chapters = active.session.chapters
        current = max(
            (index for index, chapter in enumerate(chapters) if chapter.start <= position),
            default=0,
        )
        if next_chapter:
            target_index = min(len(chapters) - 1, current + 1)
        elif position - chapters[current].start > 5.0:
            target_index = current
        else:
            target_index = max(0, current - 1)
        self._seek_to(chapters[target_index].start)

    def _change_speed(self, amount: float) -> None:
        player = self._player
        with self._lock:
            if self._active is None or player is None:
                return
            selected = round(min(3.0, max(0.5, self._playback.speed + amount)), 1)
        try:
            player.set_speed(selected)
        except PlayerError as error:
            self._set_error(error)

    def _cycle_sleep_timer(self) -> None:
        values: tuple[int | None, ...] = (None, 15, 30, 60)
        with self._lock:
            if self._active is None:
                return
            index = values.index(self._sleep_minutes)
            selected = values[(index + 1) % len(values)]
            self._sleep_minutes = selected
            self._sleep_deadline = (
                time.monotonic() + selected * 60.0 if selected is not None else None
            )
            self._notice = (
                f"Sleep timer: {selected} minutes" if selected is not None else "Sleep timer off"
            )
        self._request_frame()

    def _on_player(self, playback: Playback, event: str) -> None:
        if self._stop.is_set():
            return
        force_progress = False
        finished = False
        title = ""
        with self._lock:
            previous = self._playback
            self._playback = playback
            active = self._active
            if playback.error:
                self._error = playback.error
            if active is not None:
                title = active.session.title
                finished = event == "ended"
                force_progress = finished or (previous.playing and playback.paused)
        if active is not None and force_progress:
            self._queue_progress(close=finished, finished=finished)
        if finished:
            self.watch(_watch_text(f"Finished listening to {title}"))
        self._request_frame()

    def _queue_progress(
        self,
        *,
        close: bool,
        finished: bool = False,
        active: ActiveBook | None = None,
        playback: Playback | None = None,
    ) -> None:
        with self._lock:
            selected_active = active or self._active
            selected_playback = playback or self._playback
            settings = self._settings
            if selected_active is None or settings is None:
                return
            session_id = selected_active.session.id
            existing = self._progress_latest
            same_session = (
                existing
                if (
                    existing is not None
                    and existing[0] == session_id
                    and existing[1].item_id == selected_active.session.item_id
                )
                else None
            )
            pending = PendingProgress(
                server=settings.server,
                item_id=selected_active.session.item_id,
                current_time=selected_playback.position,
                duration=selected_active.session.duration,
                finished=finished or (same_session is not None and same_session[1].finished),
            )
            self._progress_latest = (
                session_id,
                pending,
                close or (same_session is not None and same_session[2]),
            )
            self._last_sync_position = selected_playback.position
            self._last_sync_at = time.monotonic()
        self._enqueue("progress", self._flush_progress)

    def _flush_progress(self) -> None:
        while True:
            with self._lock:
                selected = self._progress_latest
                self._progress_latest = None
            if selected is None:
                return
            session_id, pending, close = selected
            self._save_state(pending=pending)
            try:
                _, api = self._requirements()
                api.save_progress(
                    self._require_token(),
                    session_id=session_id,
                    item_id=pending.item_id,
                    current_time=pending.current_time,
                    duration=pending.duration,
                    finished=pending.finished,
                    close=close,
                )
            except (ApiError, ValueError) as error:
                with self._lock:
                    self._notice = f"Progress saved locally: {_friendly_error(error)}"
                return
            with self._lock:
                newer = self._progress_latest is not None
            if not newer:
                self._save_state(pending=None)

    def _sync_now(
        self,
        session: PlaySession,
        playback: Playback,
        *,
        close: bool,
        finished: bool,
    ) -> None:
        settings, api = self._requirements()
        pending = PendingProgress(
            server=settings.server,
            item_id=session.item_id,
            current_time=playback.position,
            duration=session.duration,
            finished=finished,
        )
        self._save_state(pending=pending)
        try:
            api.save_progress(
                self._require_token(),
                session_id=session.id,
                item_id=session.item_id,
                current_time=playback.position,
                duration=session.duration,
                finished=finished,
                close=close,
            )
        except ApiError:
            return
        self._save_state(pending=None)

    def _remember_progress(
        self,
        session: PlaySession,
        playback: Playback,
        *,
        finished: bool,
    ) -> None:
        settings = self._settings
        if settings is None:
            return
        pending = PendingProgress(
            server=settings.server,
            item_id=session.item_id,
            current_time=playback.position,
            duration=session.duration,
            finished=finished,
        )
        try:
            self._save_state(pending=pending)
        except OSError:
            pass

    def _save_state(self, *, pending: PendingProgress | None) -> None:
        store = self._state_store
        if store is None:
            return
        with self._lock:
            selected_library = self._libraries[self._library_index].id if self._libraries else None
            state = SavedState(
                selected_library_id=selected_library,
                speed=self._playback.speed,
                pending=pending,
            )
        store.save(state)
        with self._lock:
            self._saved = state

    def _search_key(self, event: KeyEvent) -> None:
        with self._lock:
            if event.key == "Esc":
                self._query = self._query_before_search
                self._searching = False
            elif event.key == "Enter":
                self._searching = False
            elif event.key == "Backspace":
                self._query = self._query[:-1]
            elif event.key == "Ctrl+u":
                self._query = ""
            elif event.text and not {"Ctrl", "Alt"}.intersection(event.modifiers):
                self._query = _search_text(self._query + event.text)
            else:
                return
            self._selected = 0
            self._clamp_selection()
        self._request_frame()

    def _login_key(self, event: KeyEvent) -> None:
        with self._lock:
            if self._phase != "login":
                return
            field = self._login_field
            if event.key in {"Tab", "Up", "Down"}:
                self._login_field = "password" if field == "username" else "username"
            elif event.key == "Enter":
                if field == "username":
                    self._login_field = "password"
                else:
                    self._submit_login_locked()
            elif event.key == "Backspace":
                if field == "username":
                    self._login_username = self._login_username[:-1]
                else:
                    self._login_password = self._login_password[:-1]
                self._error = None
            elif event.key in {"Ctrl+u", "Ctrl+U"}:
                if field == "username":
                    self._login_username = ""
                else:
                    self._login_password = ""
                self._error = None
            elif event.text and not {"Ctrl", "Alt"}.intersection(event.modifiers):
                if field == "username":
                    self._login_username = _credential_text(
                        self._login_username + event.text,
                        limit=128,
                    )
                else:
                    self._login_password = _credential_text(
                        self._login_password + event.text,
                        limit=1_024,
                    )
                self._error = None
            else:
                return
        self._request_frame()

    def _submit_login_locked(self) -> None:
        username = self._login_username.strip()
        password = self._login_password
        if not username:
            self._login_field = "username"
            self._error = "Enter your Audiobookshelf username"
            return
        if not password:
            self._login_field = "password"
            self._error = "Enter your Audiobookshelf password"
            return
        self._phase = "authenticating"
        self._error = None
        self._login_password = ""
        if not self._enqueue("login", lambda: self._authenticate(username, password)):
            self._phase = "login"
            self._login_field = "password"

    def _move_selection(self, amount: int) -> None:
        with self._lock:
            books = self._visible_books()
            if not books:
                return
            self._selected = min(len(books) - 1, max(0, self._selected + amount))
        self._request_frame()

    def _select_edge(self, *, first: bool) -> None:
        with self._lock:
            books = self._visible_books()
            if not books:
                return
            self._selected = 0 if first else len(books) - 1
        self._request_frame()

    def _visible_books(self) -> tuple[Book, ...]:
        if not self._query:
            return self._books
        needle = self._query.casefold()
        return tuple(
            book
            for book in self._books
            if needle in book.title.casefold()
            or needle in book.author.casefold()
            or needle in book.narrator.casefold()
        )

    def _clamp_selection(self) -> None:
        self._selected = min(max(0, self._selected), max(0, len(self._visible_books()) - 1))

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
                self._error = "Audiobookshelf work queue is full"
            self._request_frame()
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
            except (ApiError, PlayerError, ValueError, OSError) as error:
                self._set_error(error)
            except Exception as error:
                self.log(f"unexpected Audiobookshelf worker error: {type(error).__name__}")
                self._set_error(RuntimeError("unexpected Audiobookshelf plugin error"))
            finally:
                with self._lock:
                    self._job_tags.discard(tag)
                self._request_frame()

    def _publish_loop(self) -> None:
        last = 0.0
        while not self._stop.is_set():
            if not self._dirty.wait(0.25):
                continue
            self._dirty.clear()
            if self._stop.is_set():
                return
            remaining = 0.05 - (time.monotonic() - last)
            if remaining > 0.0:
                self._stop.wait(remaining)
            if self._stop.is_set():
                return
            self.publish(self._snapshot())
            last = time.monotonic()

    def _request_frame(self) -> None:
        self._dirty.set()

    def _snapshot(self) -> Frame:
        with self._lock:
            columns = self._columns
            rows = self._rows
            phase = self._phase
            error = self._error
            notice = self._notice
            libraries = self._libraries
            library_index = self._library_index
            books = self._visible_books()
            selected = self._selected
            query = self._query
            searching = self._searching
            login_field = self._login_field
            login_username = self._login_username
            login_password = self._login_password
            server = self._settings.server if self._settings is not None else ""
            active = self._active
            playback = self._playback
            sleep_deadline = self._sleep_deadline
            total_books = len(self._books)
            catalog_loading = "catalog" in self._job_tags

        if phase in {"login", "authenticating"}:
            return _login_frame(
                columns=columns,
                server=server,
                username=login_username,
                password=login_password,
                field=login_field,
                authenticating=phase == "authenticating",
                error=error,
            )

        lines: list[Line] = []
        if active is None:
            lines.append(Line.text("No book playing.", fg="theme:muted"))
            lines.append(Line.text("Choose a title and press Enter.", fg="theme:muted"))
        else:
            session = active.session
            marker = (
                "▶"
                if playback.playing
                else "Ⅱ"
                if playback.loaded
                else "✓"
                if _is_finished(session, playback)
                else "…"
            )
            lines.append(
                Line.from_spans(
                    Span(f"{marker} ", fg="theme:accent", bold=True),
                    Span(_fit(session.title, max(10, columns - 4)), bold=True),
                )
            )
            secondary = session.author
            chapter = _current_chapter(session.chapters, playback.position)
            if chapter is not None:
                secondary = f"{secondary} · {chapter.title}" if secondary else chapter.title
            lines.append(Line.text(_fit(secondary, columns), fg="theme:muted"))
            lines.append(_progress_line(playback, session.duration, columns))

        if sleep_deadline is not None:
            remaining = max(0, int((sleep_deadline - time.monotonic()) / 60.0) + 1)
            lines.append(Line.text(f"Sleep timer · {remaining}m", fg="theme:warning"))
        if error:
            lines.append(Line.text(_fit(error, columns), fg="theme:error"))
        elif notice:
            lines.append(Line.text(_fit(notice, columns), fg="theme:muted"))

        library_name = libraries[library_index].name if libraries else "Library"
        library_label = f"‹ {library_name} ›" if len(libraries) > 1 else library_name
        count = f"{len(books)}" + (f" / {total_books}" if query else "")
        lines.append(
            Line.from_spans(
                Span(
                    _fit(library_label, max(8, columns - len(count) - 3)),
                    fg="theme:label",
                    bold=True,
                ),
                Span(f"  {count}", fg="theme:muted"),
            )
        )
        if searching or query:
            cursor = "_" if searching else ""
            lines.append(Line.text(_fit(f"/ {query}{cursor}", columns), fg="theme:accent"))

        fixed = len(lines)
        viewport = max(1, rows - fixed - 2)
        start = min(
            max(0, selected - viewport + 1),
            max(0, len(books) - viewport),
        )
        visible = books[start : start + viewport]
        if not visible:
            message = "Loading…" if phase == "starting" or catalog_loading else "No books"
            lines.append(Line.text(message, fg="theme:muted"))
        else:
            for offset, book in enumerate(visible, start=start):
                lines.append(_book_line(book, selected=offset == selected, columns=columns))

        normal_keys = [
            "Up",
            "Down",
            "k",
            "j",
            "PageUp",
            "PageDown",
            "Home",
            "End",
            "g",
            "G",
            "Enter",
            "r",
            "/",
        ]
        if len(libraries) > 1:
            normal_keys.extend(("[", "]"))
        if query:
            normal_keys.append("Esc")
        if active is not None and playback.active:
            normal_keys.extend(("Space", "Left", "Right", "p", "n", "+", "=", "-", "s", "z"))
        bindings: tuple[Binding, ...]
        if searching:
            input_policy = InputPolicy(capture=True, paste=True)
            bindings = (
                Binding("Enter", "apply", True),
                Binding("Esc", "cancel"),
                Binding("Ctrl+U", "clear"),
            )
        else:
            input_policy = InputPolicy(keys=tuple(normal_keys), mouse=True)
            bindings_list = [
                Binding("Enter", "play", True),
                Binding("/", "search"),
                Binding("r", "refresh"),
            ]
            if active is not None and playback.active:
                bindings_list = [
                    Binding("Space", "pause" if playback.playing else "play", True),
                    Binding("← / →", "seek"),
                    Binding("p / n", "chapter"),
                    Binding("- / +", "speed"),
                    Binding("z", "sleep"),
                    Binding("s", "stop"),
                ]
            bindings = tuple(bindings_list)
        counter = phase
        if active is not None:
            counter = f"{_clock(playback.position)} · {playback.speed:.1f}×"
        return Frame(
            title="Audiobookshelf",
            counter=counter,
            lines=tuple(lines),
            bindings=bindings,
            input=input_policy,
        )

    def _set_error(self, error: object) -> None:
        with self._lock:
            self._error = _friendly_error(error)
            self._notice = None
            if self._phase == "authenticating" or (
                isinstance(error, ApiError) and error.status == 401
            ):
                self._token = None
                self._phase = "login"
                self._login_field = "password" if self._login_username else "username"
                self._login_password = ""
            elif self._phase == "starting":
                self._phase = "error"
        self._request_frame()

    def _requirements(self) -> tuple[Settings, AudiobookshelfApi]:
        if self._settings is None or self._api is None:
            raise RuntimeError("Audiobookshelf plugin has not started")
        return self._settings, self._api

    def _require_token(self) -> str:
        if not self._token:
            raise ValueError("Audiobookshelf is not authenticated")
        return self._token

    def _require_player(self) -> Player:
        if self._player is None:
            raise RuntimeError("Audiobookshelf player has not started")
        return self._player


def _login_frame(
    *,
    columns: int,
    server: str,
    username: str,
    password: str,
    field: str,
    authenticating: bool,
    error: str | None,
) -> Frame:
    lines = [
        Line.text("Sign in to Audiobookshelf", fg="theme:label", bold=True),
        Line.text(_fit(server, columns), fg="theme:muted"),
        Line.text(
            "Credentials remain in this plugin process and are never saved.", fg="theme:muted"
        ),
        Line.text(""),
    ]
    if authenticating:
        lines.append(Line.text("Signing in…", fg="theme:accent", bold=True))
        input_policy = InputPolicy(capture=True)
        bindings: tuple[Binding, ...] = ()
    else:
        lines.extend(
            (
                _login_field_line(
                    "Username",
                    username,
                    selected=field == "username",
                    columns=columns,
                ),
                _login_field_line(
                    "Password",
                    "•" * len(password),
                    selected=field == "password",
                    columns=columns,
                ),
            )
        )
        if error:
            lines.extend((Line.text(""), Line.text(_fit(error, columns), fg="theme:error")))
        input_policy = InputPolicy(capture=True, paste=True)
        bindings = (
            Binding("Tab", "field"),
            Binding("Enter", "next / sign in", True),
            Binding("Ctrl+U", "clear"),
        )
    return Frame(
        title="Audiobookshelf",
        counter="signing in" if authenticating else "login",
        lines=tuple(lines),
        bindings=bindings,
        input=input_policy,
    )


def _login_field_line(label: str, value: str, *, selected: bool, columns: int) -> Line:
    prefix = "›" if selected else " "
    available = max(1, columns - len(label) - 4)
    shown = _fit(value, available) if value else " "
    return Line.from_spans(
        Span(
            f"{prefix} {label}: ", fg="theme:accent" if selected else "theme:label", bold=selected
        ),
        Span(shown, reversed=selected),
    )


def _ordered_books(books: Sequence[Book]) -> tuple[Book, ...]:
    def key(book: Book) -> tuple[int, int, str]:
        progress = book.progress
        if progress is not None and not progress.finished and progress.current_time > 0.0:
            return (0, -progress.last_update, book.title.casefold())
        if progress is not None and progress.finished:
            return (2, -progress.last_update, book.title.casefold())
        return (1, 0, book.title.casefold())

    return tuple(sorted(books, key=key))


def _book_line(book: Book, *, selected: bool, columns: int) -> Line:
    progress = book.progress
    if progress is not None and progress.finished:
        state = "✓"
    elif progress is not None and progress.fraction > 0.0:
        state = f"{int(progress.fraction * 100):>2}%"
    else:
        state = " · "
    prefix = "›" if selected else " "
    suffix = f" — {book.author}" if book.author else ""
    text = _fit(f"{prefix} {state} {book.title}{suffix}", columns)
    return Line.text(
        text,
        fg="theme:accent" if selected else None,
        bold=selected,
        reversed=selected,
    )


def _progress_line(playback: Playback, duration: float, columns: int) -> Line:
    total = max(0.0, duration)
    fraction = min(1.0, playback.position / total) if total else 0.0
    times = f"{_clock(playback.position)} / {_clock(total)}  {playback.speed:.1f}×"
    width = max(5, min(30, columns - len(times) - 3))
    filled = min(width, max(0, round(width * fraction)))
    bar = "━" * filled + "─" * (width - filled)
    return Line.from_spans(
        Span(bar, fg="theme:accent"),
        Span(f"  {times}", fg="theme:muted"),
    )


def _current_chapter(chapters: Sequence[Chapter], position: float) -> Chapter | None:
    selected = None
    for chapter in chapters:
        if chapter.start <= position:
            selected = chapter
        else:
            break
    return selected


def _is_finished(session: PlaySession, playback: Playback) -> bool:
    return session.duration > 0.0 and playback.position >= session.duration - 2.0


def _clock(seconds: float) -> str:
    selected = max(0, int(seconds))
    hours, remainder = divmod(selected, 3_600)
    minutes, second = divmod(remainder, 60)
    if hours:
        return f"{hours}:{minutes:02d}:{second:02d}"
    return f"{minutes}:{second:02d}"


def _fit(text: str, width: int) -> str:
    selected = max(1, width)
    if len(text) <= selected:
        return text
    if selected == 1:
        return "…"
    return text[: selected - 1] + "…"


def _search_text(value: str) -> str:
    clean = "".join(
        " " if unicodedata.category(character).startswith("C") else character for character in value
    )
    return " ".join(clean.split())[:120]


def _credential_text(value: str, *, limit: int) -> str:
    return "".join(
        character for character in value if not unicodedata.category(character).startswith("C")
    )[:limit]


def _watch_text(value: str) -> str:
    clean = " ".join(value.split()) or "Finished an audiobook"
    while len(clean.encode("utf-8")) > 1_024:
        clean = clean[:-1]
    return clean


def _friendly_error(error: object) -> str:
    if isinstance(error, ApiError):
        if error.status == 401:
            return "Audiobookshelf rejected those credentials"
        if error.status == 404:
            return "That audiobook is no longer available"
    return " ".join(str(error).split())[:500] or "Audiobookshelf operation failed"
