from __future__ import annotations

import unittest

from mirador_audiobookshelf.mpv import MpvPlayer, Playback, PlayerTrack, _track_position


class RecordingMpv(MpvPlayer):
    def __init__(self, callback):
        super().__init__(callback)
        self.commands = []

    def _send(self, command):
        self.commands.append(list(command))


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


if __name__ == "__main__":
    unittest.main()
