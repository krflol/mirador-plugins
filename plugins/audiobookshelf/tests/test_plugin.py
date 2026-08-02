from __future__ import annotations

import tempfile
import time
import unittest
from pathlib import Path

from mirador_audiobookshelf.api import ApiError
from mirador_audiobookshelf.models import (
    AudioTrack,
    Book,
    Chapter,
    Library,
    Login,
    PlaySession,
    Progress,
)
from mirador_audiobookshelf.mpv import Playback
from mirador_audiobookshelf.plugin import ActiveBook, AudiobookshelfPlugin
from mirador_audiobookshelf.settings import Settings
from mirador_audiobookshelf.state import PendingProgress, SavedState, StateStore
from mirador_plugin_sdk import Frame, KeyEvent


def wait_for(predicate, *, timeout=5):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return
        time.sleep(0.02)
    raise AssertionError("condition did not become true before timeout")


class FakeApi:
    def __init__(self):
        self.progress = []
        self.login_calls = []

    def login(self, username, password):
        self.login_calls.append((username, password))
        return Login("test-token", username, "library-1")

    def libraries(self, token):
        return (Library("library-1", "Fiction"), Library("library-2", "History"))

    def books(self, token, library_id, *, limit=500, query=""):
        if library_id == "library-2":
            return (Book("history", library_id, "A History"),)
        return (
            Book("unread", library_id, "Alphabetical", author="Writer"),
            Book(
                "active",
                library_id,
                "Continue This",
                author="Narrator",
                duration=120,
                progress=Progress(current_time=30, duration=120, fraction=0.25),
            ),
        )

    def play(self, token, item_id):
        return PlaySession(
            id="session-1",
            item_id=item_id,
            duration=120,
            current_time=30,
            title="Continue This",
            author="Narrator",
            tracks=(AudioTrack(0, 0, 120, "book.m4b", "/audio", "audio/mp4"),),
            chapters=(Chapter(0, 60, "Opening"), Chapter(60, 120, "Ending")),
        )

    def stream_url(self, token, content_url):
        return f"https://audio.test{content_url}?token={token}"

    def save_progress(self, token, **values):
        self.progress.append(values)


class FakePlayer:
    def __init__(self, callback):
        self.callback = callback
        self.state = Playback()
        self.loaded = []
        self.closed = False

    def snapshot(self):
        return self.state

    def load(self, tracks, *, position, duration, speed):
        self.loaded.append(tuple(tracks))
        self.state = Playback(True, True, False, position, duration, speed, 0)
        self.callback(self.state, "changed")

    def toggle(self):
        self.state = Playback(
            self.state.active,
            self.state.loaded,
            not self.state.paused,
            self.state.position,
            self.state.duration,
            self.state.speed,
            self.state.track_index,
        )
        self.callback(self.state, "changed")

    def seek(self, position):
        self.state = Playback(
            True,
            True,
            self.state.paused,
            max(0, min(position, self.state.duration)),
            self.state.duration,
            self.state.speed,
            0,
        )
        self.callback(self.state, "changed")

    def set_speed(self, speed):
        self.state = Playback(
            True,
            True,
            self.state.paused,
            self.state.position,
            self.state.duration,
            speed,
            0,
        )
        self.callback(self.state, "changed")

    def stop(self):
        self.state = Playback(position=self.state.position, duration=self.state.duration)
        self.callback(self.state, "stopped")

    def shutdown(self):
        self.closed = True

    def finish(self):
        self.state = Playback(position=self.state.duration, duration=self.state.duration)
        self.callback(self.state, "ended")


class Harness(AudiobookshelfPlugin):
    def __init__(self, api, player, environment):
        super().__init__(
            api_factory=lambda _server, _timeout: api,
            player_factory=lambda callback, _command: player(callback),
            environment=environment,
        )
        self.frames: list[Frame] = []
        self.watched: list[str] = []

    def publish(self, frame):
        self.frames.append(frame)

    def watch(self, text):
        self.watched.append(text)

    def log(self, _message):
        pass


class PluginTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.api = FakeApi()
        self.player = None

        def player_factory(callback):
            self.player = FakePlayer(callback)
            return self.player

        self.plugin = Harness(
            self.api,
            player_factory,
            {},
        )
        self.plugin.on_start(
            {
                "server": "http://books.test",
                "state_file": str(Path(self.temporary.name) / "state.json"),
            },
            self.temporary.name,
        )
        self.addCleanup(self.plugin.on_shutdown)
        wait_for(lambda: self.plugin._phase == "login")
        self.login_frame = self.plugin._snapshot()
        self.plugin.on_paste("listener")
        self.key("Tab")
        self.plugin.on_paste("password")
        self.password_frame = self.plugin._snapshot()
        self.key("Enter")
        wait_for(lambda: self.plugin._phase == "ready")

    def key(self, key, text=None, modifiers=()):
        self.plugin.on_key(KeyEvent(key, "char", text, modifiers))

    def test_catalog_is_background_loaded_and_input_remains_host_bounded(self):
        self.assertEqual(self.api.login_calls, [("listener", "password")])
        self.assertTrue(self.login_frame.input.capture)
        self.assertTrue(self.login_frame.input.paste)
        self.assertFalse(self.login_frame.input.interrupt)
        self.assertNotIn("password", repr(self.password_frame))
        self.assertIn("••••••••", repr(self.password_frame))
        self.assertEqual(self.plugin._books[0].title, "Continue This")
        frame = self.plugin._snapshot()
        self.assertIn("Enter", frame.input.keys)
        self.assertNotIn("Space", frame.input.keys)
        self.assertNotIn("Ctrl+C", frame.input.keys)
        self.assertFalse(frame.input.capture)
        self.assertFalse(frame.input.interrupt)

    def test_playback_controls_stream_seek_speed_chapters_and_completion(self):
        self.key("Enter")
        wait_for(lambda: self.player is not None and bool(self.player.loaded))

        self.assertNotIn("test-token", repr(self.plugin._settings.mpv_command))
        self.assertIn("token=test-token", self.player.loaded[0][0].url)
        self.key("Right")
        self.assertEqual(self.player.state.position, 60)
        self.key("n")
        self.assertEqual(self.player.state.position, 60)
        self.key("+")
        self.assertEqual(self.player.state.speed, 1.1)
        self.key("Space")
        wait_for(lambda: bool(self.api.progress))
        self.player.finish()
        wait_for(lambda: bool(self.plugin.watched))

        self.assertIn("Finished listening", self.plugin.watched[0])
        wait_for(lambda: any(item["finished"] for item in self.api.progress))

    def test_search_is_the_only_arbitrary_input_capture_mode(self):
        self.key("/")
        self.key("c", "c")
        self.plugin.on_paste("ontinue\nThis")
        frame = self.plugin._snapshot()

        self.assertTrue(frame.input.capture)
        self.assertTrue(frame.input.paste)
        self.assertEqual(len(self.plugin._visible_books()), 1)
        self.key("Esc")
        self.assertFalse(self.plugin._snapshot().input.capture)

    def test_library_switch_and_non_secret_progress_journal(self):
        self.key("]")
        wait_for(lambda: self.plugin._libraries[self.plugin._library_index].id == "library-2")
        wait_for(lambda: self.plugin._books and self.plugin._books[0].id == "history")

        state = Path(self.temporary.name) / "state.json"
        wait_for(state.exists)
        encoded = state.read_text(encoding="utf-8")
        self.assertIn("library-2", encoded)
        self.assertNotIn("test-token", encoded)
        self.assertNotIn("password", encoded)


class SettingsAndStateTests(unittest.TestCase):
    def test_direct_credentials_are_rejected(self):
        with self.assertRaisesRegex(ValueError, "cannot be stored"):
            Settings.from_config(
                {"server": "http://books.test", "password": "do-not-store"},
                ".",
            )

    def test_token_environment_is_optional(self):
        settings = Settings.from_config({"server": "http://books.test"}, ".")
        self.assertIsNone(settings.token({}))
        self.assertEqual(
            settings.token({"MIRADOR_AUDIOBOOKSHELF_TOKEN": "token"}),
            "token",
        )

    def test_rejected_login_returns_to_form_and_clears_password(self):
        plugin = AudiobookshelfPlugin()
        plugin._phase = "authenticating"
        plugin._login_username = "listener"
        plugin._login_password = "must-not-survive"

        plugin._set_error(ApiError("denied", status=401))

        self.assertEqual(plugin._phase, "login")
        self.assertEqual(plugin._login_field, "password")
        self.assertEqual(plugin._login_password, "")

    def test_pending_progress_round_trips_without_a_credential(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "state.json"
            store = StateStore(path)
            expected = SavedState(
                selected_library_id="library-1",
                speed=1.4,
                pending=PendingProgress("http://books.test", "book-1", 30, 120, False),
            )
            store.save(expected)

            self.assertEqual(store.load(), expected)
            self.assertNotIn("token", path.read_text(encoding="utf-8").lower())

    def test_progress_close_is_not_carried_into_a_different_session(self):
        with tempfile.TemporaryDirectory() as directory:
            plugin = AudiobookshelfPlugin()
            plugin._settings = Settings.from_config(
                {
                    "server": "http://books.test",
                    "state_file": str(Path(directory) / "state.json"),
                },
                directory,
            )
            plugin._enqueue = lambda _tag, _action: True
            first = ActiveBook(PlaySession("session-1", "book-1", 120, 0, "One", "", (), ()))
            second = ActiveBook(PlaySession("session-2", "book-2", 120, 0, "Two", "", (), ()))

            plugin._queue_progress(
                close=True,
                finished=True,
                active=first,
                playback=Playback(position=120, duration=120),
            )
            plugin._queue_progress(
                close=False,
                active=second,
                playback=Playback(position=10, duration=120),
            )

            self.assertEqual(plugin._progress_latest[0], "session-2")
            self.assertFalse(plugin._progress_latest[1].finished)
            self.assertFalse(plugin._progress_latest[2])


if __name__ == "__main__":
    unittest.main()
