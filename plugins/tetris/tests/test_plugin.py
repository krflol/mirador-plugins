from __future__ import annotations

import itertools
import json
import tempfile
import unittest
from collections.abc import Callable
from pathlib import Path
from typing import cast

from mirador_plugin_sdk import Frame, KeyEvent
from mirador_tetris.engine import PIECE_KINDS, PieceKind
from mirador_tetris.plugin import (
    FULL_HEIGHT_ROWS,
    MIN_COLUMNS,
    MIN_ROWS,
    TetrisPlugin,
    _half_block_span,
)


class Clock:
    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


def piece_source() -> Callable[[], PieceKind]:
    pieces = itertools.cycle(PIECE_KINDS)
    return lambda: cast(PieceKind, next(pieces))


def key(name: str) -> KeyEvent:
    return KeyEvent(name, "char", name if len(name) == 1 else None, ())


class Harness(TetrisPlugin):
    def __init__(self, clock: Clock) -> None:
        super().__init__(clock=clock, source=piece_source())
        self.frames: list[Frame] = []
        self.watched: list[str] = []
        self.logged: list[str] = []

    def publish(self, frame: Frame) -> None:
        self.frames.append(frame)

    def watch(self, text: str) -> None:
        self.watched.append(text)

    def log(self, message: object) -> None:
        self.logged.append(str(message))


class PluginTests(unittest.TestCase):
    def start(self, directory: str, **config) -> tuple[Harness, Clock, Path]:
        clock = Clock()
        plugin = Harness(clock)
        state = Path(directory) / "tetris.json"
        plugin.on_start({"state_file": str(state), **config}, directory)
        self.addCleanup(plugin.on_shutdown)
        return plugin, clock, state

    def test_initial_frame_is_bounded_styled_and_never_captures_globals(self):
        with tempfile.TemporaryDirectory() as directory:
            plugin, _, _ = self.start(directory, seed=4)
            frame = plugin.frames[-1]

            self.assertEqual(frame.title, "Tetris")
            self.assertEqual(len(frame.lines), 22)
            self.assertFalse(frame.input.capture)
            reserved = {"q", "Tab", "BackTab", "?", "w", "m", "t", "Ctrl+c"}
            self.assertTrue(reserved.isdisjoint(frame.input.keys))
            self.assertIn("Space", frame.input.keys)
            self.assertTrue(any(span.text == "██" for line in frame.lines for span in line.spans))
            self.assertTrue(any(span.text == "░░" for line in frame.lines for span in line.spans))
            self.assertTrue(
                all(sum(len(span.text) for span in line.spans) <= 80 for line in frame.lines)
            )

    def test_compact_panel_fits_the_complete_board_into_the_minimum_height(self):
        with tempfile.TemporaryDirectory() as directory:
            plugin, _, _ = self.start(directory, show_ghost=False)

            plugin.on_resize(MIN_COLUMNS, MIN_ROWS)

            frame = plugin.frames[-1]
            text = [span.text for line in frame.lines for span in line.spans]
            self.assertEqual(len(frame.lines), 12)
            self.assertTrue(any(token in {"▀", "▄", "█"} for token in text))
            self.assertNotIn("░", text)
            self.assertFalse(
                any(
                    span.dim and span.text in {"▀", "▄", "█"}
                    for line in frame.lines
                    for span in line.spans
                )
            )
            self.assertTrue(
                all(
                    sum(len(span.text) for span in line.spans) <= MIN_COLUMNS
                    for line in frame.lines
                )
            )

    def test_renderer_uses_full_height_when_the_panel_has_room(self):
        with tempfile.TemporaryDirectory() as directory:
            plugin, _, _ = self.start(directory)

            plugin.on_resize(80, FULL_HEIGHT_ROWS - 1)
            self.assertEqual(len(plugin.frames[-1].lines), 12)
            plugin.on_resize(80, FULL_HEIGHT_ROWS)
            self.assertEqual(len(plugin.frames[-1].lines), FULL_HEIGHT_ROWS)

    def test_half_block_cells_preserve_both_tetromino_colours(self):
        upper = _half_block_span(("I", False), (None, False), 1)
        lower = _half_block_span((None, False), ("Z", False), 1)
        mixed = _half_block_span(("I", False), ("Z", False), 1)
        solid = _half_block_span(("T", False), ("T", False), 2)

        self.assertEqual((upper.text, upper.fg), ("▀", "ansi:14"))
        self.assertEqual((lower.text, lower.fg), ("▄", "ansi:9"))
        self.assertEqual((mixed.text, mixed.fg, mixed.bg), ("▀", "ansi:14", "ansi:9"))
        self.assertEqual((solid.text, solid.fg), ("██", "ansi:13"))

    def test_tick_applies_gravity_and_publishes_the_new_position(self):
        with tempfile.TemporaryDirectory() as directory:
            plugin, clock, _ = self.start(directory)
            old_y = plugin.game.current.y
            old_frames = len(plugin.frames)

            clock.advance(1.0)
            plugin.on_tick()

            self.assertGreater(plugin.game.current.y, old_y)
            self.assertEqual(len(plugin.frames), old_frames + 1)

    def test_movement_rotation_hold_and_drop_publish_complete_frames(self):
        with tempfile.TemporaryDirectory() as directory:
            plugin, _, _ = self.start(directory)
            start_x = plugin.game.current.x
            start_frames = len(plugin.frames)

            plugin.on_key(key("Left"))
            plugin.on_key(key("Up"))
            plugin.on_key(key("c"))
            plugin.on_key(key("Space"))

            self.assertLess(plugin.game.current.x, start_x + 1)
            self.assertIsNotNone(plugin.game.held)
            self.assertEqual(plugin.game.statistics.pieces, 1)
            self.assertEqual(len(plugin.frames), start_frames + 4)

    def test_blocked_passive_key_still_acknowledges_with_a_frame(self):
        with tempfile.TemporaryDirectory() as directory:
            plugin, _, _ = self.start(directory)
            while plugin.game.move(-1, now=0.0):
                pass
            before = len(plugin.frames)

            plugin.on_key(key("Left"))

            self.assertEqual(len(plugin.frames), before + 1)

    def test_manual_focus_and_layout_pauses_do_not_lose_the_game(self):
        with tempfile.TemporaryDirectory() as directory:
            plugin, clock, _ = self.start(directory)
            plugin.on_key(key("p"))
            self.assertTrue(plugin.game.paused)
            plugin.on_key(key("p"))
            self.assertFalse(plugin.game.paused)

            plugin.on_focus(False)
            old_y = plugin.game.current.y
            clock.advance(5.0)
            plugin.on_tick()
            self.assertTrue(plugin.game.paused)
            self.assertEqual(plugin.game.current.y, old_y)
            plugin.on_focus(True)
            self.assertFalse(plugin.game.paused)

            plugin.on_resize(MIN_COLUMNS - 1, MIN_ROWS - 1)
            self.assertTrue(plugin.game.paused)
            self.assertEqual(plugin.frames[-1].counter, "panel too small")
            plugin.on_resize(MIN_COLUMNS, MIN_ROWS)
            self.assertFalse(plugin.game.paused)

    def test_help_is_an_in_panel_pause_with_a_bounded_key_policy(self):
        with tempfile.TemporaryDirectory() as directory:
            plugin, _, _ = self.start(directory)

            plugin.on_key(key("h"))

            frame = plugin.frames[-1]
            self.assertTrue(plugin.game.paused)
            self.assertEqual(frame.title, "Tetris · Help")
            self.assertLessEqual(len(frame.lines), MIN_ROWS)
            self.assertTrue(
                all(
                    sum(len(span.text) for span in line.spans) <= MIN_COLUMNS
                    for line in frame.lines
                )
            )
            self.assertEqual(tuple(frame.input.keys), ("h", "Esc", "r"))
            self.assertTrue(
                any(
                    "Ctrl+C always exits" in span.text
                    for line in frame.lines
                    for span in line.spans
                )
            )
            plugin.on_key(key("Esc"))
            self.assertFalse(plugin.game.paused)

    def test_game_over_persists_and_announces_only_a_new_record_once(self):
        with tempfile.TemporaryDirectory() as directory:
            plugin, _, state = self.start(directory)
            plugin.game.score = 12_345
            plugin.game.lines = 42
            plugin.game.level = 5
            plugin.game.game_over = True

            plugin.on_key(key("Left"))
            plugin.on_key(key("Right"))

            self.assertEqual(plugin.watched, ["new Tetris high score: 12,345"])
            value = json.loads(state.read_text(encoding="utf-8"))
            self.assertEqual(value["high_score"], 12_345)
            self.assertEqual(value["games_played"], 1)
            self.assertEqual(plugin.frames[-1].counter, "game over · 12,345")

    def test_restart_keeps_the_record_but_resets_the_marathon(self):
        with tempfile.TemporaryDirectory() as directory:
            plugin, _, state = self.start(directory)
            plugin.game.score = 800
            plugin.game.lines = 4

            plugin.on_key(key("r"))

            self.assertEqual(plugin.game.score, 0)
            self.assertEqual(plugin.game.lines, 0)
            self.assertFalse(plugin.game.game_over)
            self.assertEqual(json.loads(state.read_text(encoding="utf-8"))["high_score"], 800)

    def test_invalid_configuration_does_not_make_shutdown_raise_a_second_error(self):
        plugin = Harness(Clock())
        with self.assertRaisesRegex(ValueError, "unknown"):
            plugin.on_start({"speed": 10}, "")
        plugin.on_shutdown()


if __name__ == "__main__":
    unittest.main()
