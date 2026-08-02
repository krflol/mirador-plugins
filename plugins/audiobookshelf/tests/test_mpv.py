from __future__ import annotations

import unittest
from unittest.mock import Mock, patch

import mirador_audiobookshelf.mpv as mpv_module
from mirador_audiobookshelf.mpv import MpvPlayer, Playback, PlayerTrack, _track_position


class RecordingMpv(MpvPlayer):
    def __init__(self, callback):
        super().__init__(callback)
        self.commands = []

    def _send(self, command):
        self.commands.append(list(command))


class StartupOrderMpv(MpvPlayer):
    def __init__(self, callback, order):
        super().__init__(callback)
        self.order = order

    def _new_endpoint(self):
        return "test-endpoint"

    def _connect(self, endpoint):
        self.order.append(("connect", endpoint))
        return Mock()

    def _send(self, command):
        self.order.append(("send", list(command)))


class MpvTests(unittest.TestCase):
    def setUp(self):
        self.events = []
        self.player = RecordingMpv(lambda state, event: self.events.append((state, event)))
        self.tracks = (
            PlayerTrack("https://example.test/one?token=secret", 0, 60, "One"),
            PlayerTrack("https://example.test/two?token=secret", 60, 90, "Two"),
        )
        self.player._tracks = self.tracks
        self.player._playback = Playback(
            active=True,
            duration=150,
            speed=1.2,
        )

    def test_track_selection_maps_global_book_time_to_one_file(self):
        self.assertEqual(_track_position(self.tracks, 75), (1, 15))
        self.assertEqual(_track_position(self.tracks, 999), (1, 90))

    def test_file_loaded_applies_seek_speed_and_play_state(self):
        self.player._load_track(1, 15, play_after=True)
        self.player._handle_message({"event": "file-loaded"})

        self.assertEqual(
            self.player.commands,
            [
                ["set_property", "pause", True],
                ["loadfile", self.tracks[1].url, "replace"],
                ["set_property", "time-pos", 15],
                ["set_property", "speed", 1.2],
                ["set_property", "pause", False],
            ],
        )
        self.assertTrue(self.player.snapshot().playing)
        self.assertEqual(self.player.snapshot().position, 75)

    def test_eof_advances_tracks_then_reports_the_end_of_the_book(self):
        self.player._playback = Playback(
            active=True,
            loaded=True,
            paused=False,
            duration=150,
            track_index=0,
        )
        self.player._handle_message({"event": "end-file", "reason": "eof"})
        self.assertEqual(self.player.commands[-1], ["loadfile", self.tracks[1].url, "replace"])

        self.player._handle_message({"event": "file-loaded"})
        self.player._handle_message({"event": "end-file", "reason": "eof"})
        self.assertEqual(self.events[-1][1], "ended")
        self.assertEqual(self.events[-1][0].position, 150)
        self.assertFalse(self.events[-1][0].active)

    def test_observed_time_is_book_global_and_bounded_to_the_track(self):
        self.player._playback = Playback(
            active=True,
            loaded=True,
            paused=False,
            duration=150,
            track_index=1,
        )
        self.player._property("time-pos", 12.5)
        self.assertEqual(self.player.snapshot().position, 72.5)
        self.player._property("time-pos", 999)
        self.assertEqual(self.player.snapshot().position, 150)

    def test_callback_failure_does_not_kill_the_player_control_path(self):
        player = MpvPlayer(lambda _state, _event: (_ for _ in ()).throw(RuntimeError("boom")))
        player._publish("changed")

    def test_start_subscribes_before_reader_blocks_on_windows_pipe(self):
        order = []
        player = StartupOrderMpv(lambda _state, _event: None, order)
        process = Mock()
        process.poll.return_value = None
        reader = Mock()
        reader.start.side_effect = lambda: order.append(("reader", "start"))

        with (
            patch.object(mpv_module.subprocess, "Popen", return_value=process),
            patch.object(mpv_module.threading, "Thread", return_value=reader),
        ):
            player.start()

        self.assertEqual(
            order,
            [
                ("connect", "test-endpoint"),
                ("send", ["observe_property", 1, "pause"]),
                ("send", ["observe_property", 2, "time-pos"]),
                ("send", ["observe_property", 3, "speed"]),
                ("reader", "start"),
            ],
        )

    def test_windows_pipe_reader_only_reads_bytes_reported_as_available(self):
        events = []

        def close_after_message(state, event):
            events.append((state, event))
            player._closing = True

        player = MpvPlayer(close_after_message)
        message = b'{"event":"property-change","name":"pause","data":false}\n'
        stream = Mock()
        stream.read.return_value = message
        player._stream = stream
        with patch.object(mpv_module, "_windows_pipe_available", return_value=len(message)):
            player._read_windows_pipe()

        stream.read.assert_called_once_with(len(message))
        self.assertEqual(events[-1][1], "changed")
        self.assertFalse(events[-1][0].paused)


if __name__ == "__main__":
    unittest.main()
