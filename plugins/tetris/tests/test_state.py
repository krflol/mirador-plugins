from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from mirador_tetris.settings import Settings
from mirador_tetris.state import MAX_STATE_BYTES, Records, StateStore


class SettingsTests(unittest.TestCase):
    def test_configuration_is_typed_and_relative_state_paths_use_the_host_cwd(self):
        with tempfile.TemporaryDirectory() as directory:
            settings = Settings.from_config(
                {
                    "start_level": 4,
                    "show_ghost": False,
                    "watch_high_scores": False,
                    "seed": 42,
                    "state_file": "records.json",
                },
                directory,
            )

            self.assertEqual(settings.start_level, 4)
            self.assertFalse(settings.show_ghost)
            self.assertFalse(settings.watch_high_scores)
            self.assertEqual(settings.seed, 42)
            self.assertEqual(settings.state_file, (Path(directory) / "records.json").resolve())

    def test_unknown_or_wrongly_typed_configuration_is_rejected(self):
        with self.assertRaisesRegex(ValueError, "unknown"):
            Settings.from_config({"speed": 99}, "")
        with self.assertRaisesRegex(ValueError, "start_level"):
            Settings.from_config({"start_level": True}, "")
        with self.assertRaisesRegex(ValueError, "show_ghost"):
            Settings.from_config({"show_ghost": "yes"}, "")
        with self.assertRaisesRegex(ValueError, "seed"):
            Settings.from_config({"seed": False}, "")


class StateTests(unittest.TestCase):
    def test_records_round_trip_through_an_atomic_json_file(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "records.json"
            store = StateStore(path)
            expected = Records(high_score=12_345, best_lines=88, best_level=9, games_played=4)

            store.save(expected)

            self.assertEqual(store.load(), expected)
            value = json.loads(path.read_text(encoding="utf-8"))
            self.assertNotIn("token", value)

    def test_corrupt_oversized_and_wrongly_typed_state_falls_back_safely(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "records.json"
            store = StateStore(path)
            path.write_text("not json", encoding="utf-8")
            self.assertEqual(store.load(), Records())
            path.write_bytes(b"x" * (MAX_STATE_BYTES + 1))
            self.assertEqual(store.load(), Records())
            path.write_text(
                json.dumps(
                    {
                        "high_score": -3,
                        "best_lines": "many",
                        "best_level": False,
                        "games_played": 2,
                    }
                ),
                encoding="utf-8",
            )
            self.assertEqual(store.load(), Records(games_played=2))


if __name__ == "__main__":
    unittest.main()
