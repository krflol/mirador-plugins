from __future__ import annotations

import json
import threading
import unittest
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest.mock import patch

from mirador_audiobookshelf.api import ApiError, AudiobookshelfApi, normalize_server_url


class Handler(BaseHTTPRequestHandler):
    requests: list[tuple[str, str, str | None, bytes]] = []

    def do_GET(self):
        self._handle()

    def do_POST(self):
        self._handle()

    def do_PATCH(self):
        self._handle()

    def log_message(self, *_args):
        pass

    def _handle(self):
        length = int(self.headers.get("Content-Length", "0"))
        body = self.rfile.read(length)
        path = urllib.parse.urlsplit(self.path).path
        type(self).requests.append(
            (self.command, self.path, self.headers.get("Authorization"), body)
        )
        if path == "/login":
            self._json(
                {
                    "user": {
                        "username": "listener",
                        "accessToken": "access token",
                    },
                    "userDefaultLibraryId": "library-1",
                }
            )
        elif path == "/api/libraries":
            self._json(
                {
                    "libraries": [
                        {"id": "library-1", "name": "Books", "mediaType": "book"},
                        {"id": "podcasts", "name": "Podcasts", "mediaType": "podcast"},
                    ]
                }
            )
        elif path == "/api/libraries/library-1/items":
            items = [
                self._book("book-1", "A Book"),
                self._book("book-2", "Another Book"),
                self._book("book-3", "Last Book"),
            ]
            query = urllib.parse.parse_qs(urllib.parse.urlsplit(self.path).query)
            page = int(query.get("page", ["0"])[0])
            limit = int(query.get("limit", ["50"])[0])
            start = page * limit
            self._json({"results": items[start : start + limit], "total": len(items)})
        elif path == "/api/items/book-1/play":
            self._json(
                {
                    "id": "session-1",
                    "libraryItemId": "book-1",
                    "duration": 120,
                    "currentTime": 30,
                    "displayTitle": "A Book",
                    "displayAuthor": "An Author",
                    "audioTracks": [
                        {
                            "index": 0,
                            "startOffset": 0,
                            "duration": 120,
                            "title": "book.m4b",
                            "contentUrl": "/api/items/book-1/file/audio",
                            "mimeType": "audio/mp4",
                        }
                    ],
                    "chapters": [{"start": 0, "end": 120, "title": "Opening"}],
                }
            )
        elif path == "/api/session/session-1/sync":
            self._json({"error": "session expired"}, status=404)
        elif path == "/api/me/progress/book-1":
            self._json({"success": True})
        elif path == "/too-large":
            self.send_response(200)
            self.send_header("Content-Length", str(9 * 1024 * 1024))
            self.end_headers()
        else:
            self._json({"error": "missing"}, status=404)

    @staticmethod
    def _book(identifier, title):
        return {
            "id": identifier,
            "libraryId": "library-1",
            "media": {
                "duration": 120,
                "metadata": {"title": title, "authorName": "An Author"},
            },
            "userMediaProgress": {"currentTime": 30, "duration": 120},
        }

    def _json(self, value, *, status=200):
        encoded = json.dumps(value).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(encoded)))
        self.end_headers()
        self.wfile.write(encoded)


class ApiTests(unittest.TestCase):
    def setUp(self):
        Handler.requests = []
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        host, port = self.server.server_address
        self.api = AudiobookshelfApi(f"http://{host}:{port}", timeout=2)

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=2)

    def test_login_catalog_play_and_progress_match_the_existing_client(self):
        login = self.api.login("listener", "password")
        libraries = self.api.libraries(login.token)
        books = self.api.books(login.token, libraries[0].id, limit=1)
        session = self.api.play(login.token, books[0].id)
        self.api.save_progress(
            login.token,
            session_id=session.id,
            item_id=session.item_id,
            current_time=45,
            duration=session.duration,
            finished=False,
        )

        self.assertEqual(login.default_library_id, "library-1")
        self.assertEqual([library.id for library in libraries], ["library-1"])
        self.assertEqual(books[0].progress.current_time, 30)
        self.assertEqual(session.tracks[0].mime_type, "audio/mp4")
        self.assertEqual(
            [request[0] for request in Handler.requests[-2:]],
            ["POST", "PATCH"],
            "a missing play session must fall back to item progress",
        )
        play_body = json.loads(Handler.requests[-3][3])
        self.assertTrue(play_body["forceDirectPlay"])
        self.assertEqual(play_body["mediaPlayer"]["name"], "mpv")
        self.assertEqual(Handler.requests[1][2], "Bearer access token")
        catalog_query = urllib.parse.parse_qs(urllib.parse.urlsplit(Handler.requests[2][1]).query)
        self.assertEqual(catalog_query["page"], ["0"])
        self.assertEqual(catalog_query["limit"], ["1"])
        self.assertEqual(catalog_query["minified"], ["1"])

    def test_catalog_is_fetched_in_bounded_pages(self):
        with patch("mirador_audiobookshelf.api.CATALOG_PAGE_SIZE", 2):
            books = self.api.books("access token", "library-1", limit=3)

        requests = [
            urllib.parse.parse_qs(urllib.parse.urlsplit(request[1]).query)
            for request in Handler.requests
        ]
        self.assertEqual([book.id for book in books], ["book-1", "book-2", "book-3"])
        self.assertEqual([query["page"] for query in requests], [["0"], ["1"]])
        self.assertEqual([query["limit"] for query in requests], [["2"], ["2"]])
        self.assertTrue(all(query["minified"] == ["1"] for query in requests))

    def test_stream_token_is_encoded_and_replaces_an_old_token(self):
        result = self.api.stream_url(
            "a token with spaces",
            "/api/items/book-1/file/Part One.m4b?token=old&quality=original",
        )
        parsed = urllib.parse.urlsplit(result)
        values = urllib.parse.parse_qs(parsed.query)

        self.assertEqual(values["token"], ["a token with spaces"])
        self.assertEqual(values["quality"], ["original"])
        self.assertNotIn("old", result)
        self.assertIn("Part%20One.m4b", result)
        self.assertIn(
            "Part%20Two.m4b",
            self.api.stream_url("secret", "/audio/Part%20Two.m4b"),
        )

    def test_access_token_is_never_attached_to_a_cross_origin_stream(self):
        with self.assertRaisesRegex(ApiError, "cross-origin"):
            self.api.stream_url("secret", "https://attacker.example/audio.m4b")
        with self.assertRaisesRegex(ApiError, "embedded credentials"):
            self.api.stream_url("secret", f"http://user:pass@{self.api.server[7:]}/audio.m4b")

    def test_server_urls_are_normalized_without_accepting_embedded_credentials(self):
        self.assertEqual(
            normalize_server_url("books.example.test:13378/root/"),
            "http://books.example.test:13378/root",
        )
        with self.assertRaisesRegex(ValueError, "must not be embedded"):
            normalize_server_url("http://user:password@books.example.test")
        with self.assertRaisesRegex(ValueError, "invalid port"):
            normalize_server_url("http://books.example.test:not-a-port")

    def test_response_size_is_bounded_before_reading_the_body(self):
        with self.assertRaisesRegex(ApiError, "8 MiB"):
            self.api._request("GET", "/too-large")


if __name__ == "__main__":
    unittest.main()
