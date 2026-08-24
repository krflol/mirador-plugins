"""Bounded domain values parsed from the Audiobookshelf-compatible API."""

from __future__ import annotations

import math
import unicodedata
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

MAX_ID_CHARACTERS = 256
MAX_TEXT_CHARACTERS = 1_024
MAX_TRACKS = 2_000
MAX_CHAPTERS = 5_000


@dataclass(frozen=True, slots=True)
class Login:
    token: str
    username: str = ""
    default_library_id: str | None = None


@dataclass(frozen=True, slots=True)
class Library:
    id: str
    name: str
    media_type: str = "book"


@dataclass(frozen=True, slots=True)
class Progress:
    current_time: float = 0.0
    duration: float = 0.0
    fraction: float = 0.0
    finished: bool = False
    last_update: int = 0


@dataclass(frozen=True, slots=True)
class AudioTrack:
    index: int
    start_offset: float
    duration: float
    title: str
    content_url: str
    mime_type: str | None = None


@dataclass(frozen=True, slots=True)
class Chapter:
    start: float
    end: float
    title: str


@dataclass(frozen=True, slots=True)
class Book:
    id: str
    library_id: str
    title: str
    author: str = ""
    narrator: str = ""
    duration: float = 0.0
    progress: Progress | None = None
    tracks: tuple[AudioTrack, ...] = field(default_factory=tuple)
    chapters: tuple[Chapter, ...] = field(default_factory=tuple)


@dataclass(frozen=True, slots=True)
class PlaySession:
    id: str
    item_id: str
    duration: float
    current_time: float
    title: str
    author: str
    tracks: tuple[AudioTrack, ...]
    chapters: tuple[Chapter, ...]


def parse_login(value: Any) -> Login:
    root = _mapping(value, "login response")
    user = _mapping(root.get("user", {}), "login user")
    token = _plain(user.get("accessToken") or user.get("token"), "access token", secret=True)
    if not token:
        raise ValueError("the server login response did not include an access token")
    default_library = _optional_id(root.get("userDefaultLibraryId"))
    return Login(
        token=token,
        username=_plain(user.get("username"), "username"),
        default_library_id=default_library,
    )


def parse_libraries(value: Any) -> tuple[Library, ...]:
    root = _mapping(value, "library response")
    raw = _sequence(root.get("libraries", []), "libraries")
    libraries: list[Library] = []
    for item in raw[:500]:
        entry = _mapping(item, "library")
        identifier = _identifier(entry.get("id"), "library id")
        libraries.append(
            Library(
                id=identifier,
                name=_plain(entry.get("name"), "library name") or "Untitled library",
                media_type=_plain(entry.get("mediaType"), "library media type") or "book",
            )
        )
    return tuple(libraries)


def parse_books(value: Any, *, limit: int) -> tuple[Book, ...]:
    root = _mapping(value, "items response")
    raw = _sequence(root.get("results", []), "results")
    return tuple(parse_book(item) for item in raw[:limit])


def parse_book(value: Any) -> Book:
    root = _mapping(value, "library item")
    media = _mapping(root.get("media", {}), "book media")
    metadata = _mapping(media.get("metadata", {}), "book metadata")
    progress_value = root.get("userMediaProgress")
    return Book(
        id=_identifier(root.get("id"), "book id"),
        library_id=_optional_id(root.get("libraryId")) or "",
        title=_plain(metadata.get("title"), "book title") or "Untitled",
        author=_plain(metadata.get("authorName"), "book author"),
        narrator=_plain(metadata.get("narratorName"), "book narrator"),
        duration=_number(media.get("duration")),
        progress=parse_progress(progress_value) if isinstance(progress_value, Mapping) else None,
        tracks=_tracks(media.get("tracks", [])),
        chapters=_chapters(media.get("chapters", [])),
    )


def parse_progress(value: Any) -> Progress:
    root = _mapping(value, "media progress")
    duration = _number(root.get("duration"))
    current = _number(root.get("currentTime"))
    fraction = _number(root.get("progress"))
    if fraction <= 0.0 and duration > 0.0:
        fraction = current / duration
    return Progress(
        current_time=min(current, duration) if duration > 0.0 else current,
        duration=duration,
        fraction=min(1.0, fraction),
        finished=root.get("isFinished") is True,
        last_update=_integer(root.get("lastUpdate")),
    )


def parse_play_session(value: Any) -> PlaySession:
    root = _mapping(value, "play response")
    tracks = _tracks(root.get("audioTracks", []))
    if not tracks:
        raise ValueError("the server returned a play session with no audio tracks")
    duration = _number(root.get("duration"))
    if duration <= 0.0:
        duration = max((track.start_offset + track.duration for track in tracks), default=0.0)
    current = _number(root.get("currentTime"))
    return PlaySession(
        id=_identifier(root.get("id"), "play session id"),
        item_id=_identifier(root.get("libraryItemId"), "play session item id"),
        duration=duration,
        current_time=min(current, duration) if duration > 0.0 else current,
        title=_plain(root.get("displayTitle"), "display title") or "Untitled",
        author=_plain(root.get("displayAuthor"), "display author"),
        tracks=tracks,
        chapters=_chapters(root.get("chapters", [])),
    )


def _tracks(value: Any) -> tuple[AudioTrack, ...]:
    raw = _sequence(value, "audio tracks")
    tracks: list[AudioTrack] = []
    for position, item in enumerate(raw[:MAX_TRACKS]):
        entry = _mapping(item, "audio track")
        content_url = _plain(entry.get("contentUrl"), "track content URL", secret=True)
        if not content_url:
            continue
        tracks.append(
            AudioTrack(
                index=_integer(entry.get("index"), default=position),
                start_offset=_number(entry.get("startOffset")),
                duration=_number(entry.get("duration")),
                title=_plain(entry.get("title"), "track title") or f"Track {position + 1}",
                content_url=content_url,
                mime_type=_optional_plain(entry.get("mimeType"), "track MIME type"),
            )
        )
    return tuple(sorted(tracks, key=lambda track: (track.index, track.start_offset)))


def _chapters(value: Any) -> tuple[Chapter, ...]:
    raw = _sequence(value, "chapters")
    chapters: list[Chapter] = []
    for position, item in enumerate(raw[:MAX_CHAPTERS]):
        entry = _mapping(item, "chapter")
        start = _number(entry.get("start"))
        end = max(start, _number(entry.get("end")))
        chapters.append(
            Chapter(
                start=start,
                end=end,
                title=_plain(entry.get("title"), "chapter title") or f"Chapter {position + 1}",
            )
        )
    return tuple(sorted(chapters, key=lambda chapter: chapter.start))


def _mapping(value: Any, name: str) -> Mapping[str, Any]:
    if not isinstance(value, Mapping):
        raise ValueError(f"{name} must be a JSON object")
    return value


def _sequence(value: Any, name: str) -> Sequence[Any]:
    if isinstance(value, (str, bytes)) or not isinstance(value, Sequence):
        raise ValueError(f"{name} must be a JSON array")
    return value


def _identifier(value: Any, name: str) -> str:
    selected = _plain(value, name, secret=True)
    if not selected:
        raise ValueError(f"{name} must be a non-empty string")
    if len(selected) > MAX_ID_CHARACTERS:
        raise ValueError(f"{name} is too long")
    return selected


def _optional_id(value: Any) -> str | None:
    if value is None:
        return None
    return _identifier(value, "identifier")


def _plain(value: Any, name: str, *, secret: bool = False) -> str:
    if value is None:
        return ""
    if not isinstance(value, str):
        raise ValueError(f"{name} must be a string")
    if secret:
        if any(unicodedata.category(character) == "Cc" for character in value):
            raise ValueError(f"{name} contains control characters")
        return value[:MAX_TEXT_CHARACTERS]
    clean = "".join(
        " " if unicodedata.category(character).startswith("C") else character for character in value
    )
    return " ".join(clean.split())[:MAX_TEXT_CHARACTERS]


def _optional_plain(value: Any, name: str) -> str | None:
    if value is None:
        return None
    return _plain(value, name) or None


def _number(value: Any) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return 0.0
    selected = float(value)
    return selected if math.isfinite(selected) and selected >= 0.0 else 0.0


def _integer(value: Any, *, default: int = 0) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        return default
    return max(0, value)
