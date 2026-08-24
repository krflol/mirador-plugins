"""Small bounded HTTP client for the Audiobookshelf-compatible endpoints."""

from __future__ import annotations

import json
import platform
import urllib.error
import urllib.parse
import urllib.request
import uuid
from collections.abc import Mapping
from typing import Any

from .models import (
    Book,
    Library,
    Login,
    PlaySession,
    parse_book,
    parse_books,
    parse_libraries,
    parse_login,
    parse_play_session,
)

MAX_RESPONSE_BYTES = 8 * 1024 * 1024
MAX_ERROR_BYTES = 16 * 1024
CATALOG_PAGE_SIZE = 50
USER_AGENT = "mirador-audiobookshelf/0.1.0"


class ApiError(RuntimeError):
    """A bounded transport, status, or response error."""

    def __init__(self, message: str, *, status: int | None = None) -> None:
        super().__init__(message)
        self.status = status


class AudiobookshelfApi:
    def __init__(self, server: str, *, timeout: float = 15.0) -> None:
        self.server = normalize_server_url(server)
        self.timeout = min(60.0, max(1.0, timeout))
        self.device_id = f"mirador-{uuid.uuid4().hex}"

    def login(self, username: str, password: str) -> Login:
        if not username.strip() or not password:
            raise ApiError("Audiobookshelf username and password are required")
        return parse_login(
            self._request(
                "POST",
                "/login",
                payload={"username": username.strip(), "password": password},
            )
        )

    def libraries(self, token: str) -> tuple[Library, ...]:
        return tuple(
            library
            for library in parse_libraries(self._request("GET", "/api/libraries", token=token))
            if library.media_type in {"", "book"}
        )

    def books(
        self,
        token: str,
        library_id: str,
        *,
        limit: int = 500,
        query: str = "",
    ) -> tuple[Book, ...]:
        bounded = min(500, max(1, limit))
        selected_query = query.strip()[:200]
        books: list[Book] = []
        seen: set[str] = set()
        page = 0
        page_limit = min(CATALOG_PAGE_SIZE, bounded)
        while len(books) < bounded:
            parameters = {
                "page": str(page),
                "limit": str(page_limit),
                "minified": "1",
            }
            if selected_query:
                parameters["q"] = selected_query
            value = self._request(
                "GET",
                f"/api/libraries/{_path_part(library_id)}/items",
                token=token,
                query=parameters,
            )
            page_books = parse_books(value, limit=page_limit)
            new_books = tuple(book for book in page_books if book.id not in seen)
            books.extend(new_books)
            seen.update(book.id for book in new_books)

            total = _catalog_total(value)
            if (
                not page_books
                or len(page_books) < page_limit
                or len(books) >= bounded
                or (total is not None and len(books) >= total)
                or not new_books
            ):
                break
            page += 1
        return tuple(books[:bounded])

    def book(self, token: str, item_id: str) -> Book:
        value = self._request(
            "GET",
            f"/api/items/{_path_part(item_id)}",
            token=token,
            query={"include": "progress"},
        )
        return parse_book(value)

    def play(self, token: str, item_id: str) -> PlaySession:
        payload = {
            "deviceInfo": {
                "deviceId": self.device_id,
                "clientName": "Mirador Audiobookshelf",
                "clientVersion": "0.1.0",
                "manufacturer": platform.system() or "Unknown",
                "model": "Mirador external panel",
                "sdkVersion": 0,
            },
            "mediaPlayer": {"name": "mpv", "version": "external"},
            "forceDirectPlay": True,
            "forceTranscode": False,
        }
        return parse_play_session(
            self._request(
                "POST",
                f"/api/items/{_path_part(item_id)}/play",
                token=token,
                payload=payload,
            )
        )

    def save_progress(
        self,
        token: str,
        *,
        session_id: str | None,
        item_id: str,
        current_time: float,
        duration: float,
        finished: bool,
        close: bool = False,
    ) -> None:
        current = min(max(0.0, current_time), max(0.0, duration)) if duration else 0.0
        report = {
            "currentTime": current,
            "duration": max(0.0, duration),
            "progress": current / duration if duration > 0.0 else 0.0,
            "isFinished": finished,
            "timeListened": 0.0,
        }
        if session_id:
            action = "close" if close else "sync"
            try:
                self._request(
                    "POST",
                    f"/api/session/{_path_part(session_id)}/{action}",
                    token=token,
                    payload=report,
                )
                return
            except ApiError as error:
                if error.status != 404:
                    raise
        self._request(
            "PATCH",
            f"/api/me/progress/{_path_part(item_id)}",
            token=token,
            payload=report,
        )

    def stream_url(self, token: str, content_url: str) -> str:
        value = content_url.strip()
        split = urllib.parse.urlsplit(value)
        if split.scheme:
            if split.scheme not in {"http", "https"} or not split.hostname:
                raise ApiError("the server returned an unsupported audio URL")
            if split.username or split.password:
                raise ApiError("the server returned an audio URL with embedded credentials")
            if _origin(split) != _origin(urllib.parse.urlsplit(self.server)):
                raise ApiError("the server returned a cross-origin audio URL")
            absolute = value
        elif split.netloc:
            raise ApiError("the server returned an unsupported audio URL")
        else:
            absolute = self._url(value)
        parsed = urllib.parse.urlsplit(absolute)
        path = _quote_url_path(parsed.path)
        parameters = urllib.parse.parse_qsl(parsed.query, keep_blank_values=True)
        parameters = [(key, item) for key, item in parameters if key != "token"]
        parameters.append(("token", token))
        return urllib.parse.urlunsplit(
            (parsed.scheme, parsed.netloc, path, urllib.parse.urlencode(parameters), "")
        )

    def _request(
        self,
        method: str,
        path: str,
        *,
        token: str | None = None,
        payload: Mapping[str, Any] | None = None,
        query: Mapping[str, str] | None = None,
    ) -> Any:
        body = None
        headers = {"Accept": "application/json", "User-Agent": USER_AGENT}
        if payload is not None:
            body = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
            headers["Content-Type"] = "application/json; charset=utf-8"
        if token:
            headers["Authorization"] = f"Bearer {token}"
        request = urllib.request.Request(
            self._url(path, query=query),
            data=body,
            headers=headers,
            method=method,
        )
        try:
            with urllib.request.urlopen(request, timeout=self.timeout) as response:  # noqa: S310
                declared = response.headers.get("Content-Length")
                if declared and declared.isdigit() and int(declared) > MAX_RESPONSE_BYTES:
                    raise ApiError("Audiobookshelf response exceeded the 8 MiB limit")
                encoded = response.read(MAX_RESPONSE_BYTES + 1)
        except urllib.error.HTTPError as error:
            encoded = error.read(MAX_ERROR_BYTES + 1)
            message = _error_message(encoded) or f"Audiobookshelf returned HTTP {error.code}"
            raise ApiError(message, status=error.code) from None
        except (urllib.error.URLError, TimeoutError, OSError) as error:
            reason = getattr(error, "reason", error)
            raise ApiError(f"could not reach Audiobookshelf: {_one_line(reason)}") from None
        if len(encoded) > MAX_RESPONSE_BYTES:
            raise ApiError("Audiobookshelf response exceeded the 8 MiB limit")
        if not encoded:
            return {}
        try:
            return json.loads(encoded.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            raise ApiError("Audiobookshelf returned invalid JSON") from None

    def _url(self, path: str, *, query: Mapping[str, str] | None = None) -> str:
        server = urllib.parse.urlsplit(self.server)
        base_path = server.path.rstrip("/")
        selected = "/" + path.lstrip("/")
        address = urllib.parse.urlunsplit(
            (server.scheme, server.netloc, base_path + selected, "", "")
        )
        if not query:
            return address
        return address + "?" + urllib.parse.urlencode(query)


def normalize_server_url(value: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError("Audiobookshelf `server` must be a non-empty URL")
    selected = value.strip().rstrip("/")
    if "://" not in selected:
        selected = "http://" + selected
    parsed = urllib.parse.urlsplit(selected)
    if parsed.scheme not in {"http", "https"} or not parsed.hostname:
        raise ValueError("Audiobookshelf `server` must use http:// or https://")
    try:
        _ = parsed.port
    except ValueError:
        raise ValueError("Audiobookshelf `server` has an invalid port") from None
    if parsed.username or parsed.password:
        raise ValueError("Audiobookshelf credentials must not be embedded in the server URL")
    if parsed.query or parsed.fragment:
        raise ValueError("Audiobookshelf `server` must not contain a query or fragment")
    return urllib.parse.urlunsplit((parsed.scheme, parsed.netloc, parsed.path.rstrip("/"), "", ""))


def _path_part(value: str) -> str:
    if not isinstance(value, str) or not value or len(value) > 256:
        raise ValueError("Audiobookshelf identifier is invalid")
    return urllib.parse.quote(value, safe="")


def _origin(value: urllib.parse.SplitResult) -> tuple[str, str, int | None]:
    try:
        port = value.port
    except ValueError:
        raise ApiError("the server returned an invalid audio URL") from None
    if port is None:
        port = 443 if value.scheme == "https" else 80
    return value.scheme.lower(), (value.hostname or "").lower(), port


def _catalog_total(value: Any) -> int | None:
    if not isinstance(value, Mapping):
        return None
    total = value.get("total")
    if isinstance(total, bool) or not isinstance(total, int) or total < 0:
        return None
    return min(total, 1_000_000)


def _quote_url_path(value: str) -> str:
    hexadecimal = frozenset("0123456789abcdefABCDEF")
    for index, character in enumerate(value):
        if character == "%" and (
            index + 2 >= len(value)
            or value[index + 1] not in hexadecimal
            or value[index + 2] not in hexadecimal
        ):
            raise ApiError("the server returned an invalid audio URL")
    return urllib.parse.quote(value, safe="/%:@!$&'()*+,;=-._~")


def _error_message(encoded: bytes) -> str:
    try:
        value = json.loads(encoded[:MAX_ERROR_BYTES].decode("utf-8", errors="replace"))
    except json.JSONDecodeError:
        return ""
    if isinstance(value, Mapping):
        message = value.get("error") or value.get("message")
        if isinstance(message, str):
            return _one_line(message)[:500]
    return ""


def _one_line(value: object) -> str:
    return " ".join(str(value).split())[:500] or "network error"
