from __future__ import annotations

import itertools
import random
import unittest
from collections.abc import Callable
from typing import cast

from mirador_tetris.engine import (
    BOARD_COLUMNS,
    BOARD_ROWS,
    MAX_LOCK_RESETS,
    PIECE_KINDS,
    Piece,
    PieceKind,
    SevenBag,
    TetrisGame,
)


def piece_source(*pieces: PieceKind) -> Callable[[], PieceKind]:
    values = itertools.cycle(pieces or PIECE_KINDS)
    return lambda: cast(PieceKind, next(values))


def fill_rows(game: TetrisGame, rows: range, *, hole: int) -> None:
    for y in rows:
        for x in range(BOARD_COLUMNS):
            if x != hole:
                game.board[y][x] = "Z"


class SevenBagTests(unittest.TestCase):
    def test_each_bag_contains_all_seven_tetrominoes(self):
        bag = SevenBag(random.Random(42))
        pieces = [bag.take() for _ in range(21)]

        for index in range(0, 21, 7):
            self.assertEqual(set(pieces[index : index + 7]), set(PIECE_KINDS))


class MovementTests(unittest.TestCase):
    def test_preview_and_ghost_are_available_from_the_first_piece(self):
        game = TetrisGame(source=piece_source("I", "J", "L", "O", "S", "T", "Z"))

        self.assertEqual(game.current.kind, "I")
        self.assertEqual(game.next_pieces, ("J", "L", "O", "S", "T"))
        self.assertGreater(game.ghost_y(), game.current.y)
        cells = [cell for row in game.display_grid() for cell in row]
        self.assertEqual(sum(kind == "I" and not ghost for kind, ghost in cells), 4)
        self.assertEqual(sum(kind == "I" and ghost for kind, ghost in cells), 4)

    def test_horizontal_movement_stops_at_both_walls(self):
        game = TetrisGame(source=piece_source("T"))

        while game.move(-1, now=0.0):
            pass
        left = game.current.x
        self.assertFalse(game.move(-1, now=0.0))
        while game.move(1, now=0.0):
            pass
        self.assertGreater(game.current.x, left)
        self.assertFalse(game.move(1, now=0.0))

    def test_srs_kick_moves_a_rotation_away_from_the_left_wall(self):
        game = TetrisGame(source=piece_source("T"))
        game.current = Piece("T", rotation=1, x=-1, y=5)
        self.assertTrue(game.can_place(game.current))

        self.assertTrue(game.rotate(-1, now=0.0))

        self.assertEqual(game.current.rotation, 0)
        self.assertEqual(game.current.x, 0)
        self.assertEqual(game.last_rotation_kick, 1)

    def test_i_piece_uses_its_distinct_srs_floor_kick_table(self):
        game = TetrisGame(source=piece_source("I"))
        game.current = Piece("I", rotation=0, x=3, y=20)
        self.assertTrue(game.can_place(game.current))

        self.assertTrue(game.rotate(1, now=0.0))

        self.assertEqual(game.current.rotation, 1)
        self.assertEqual((game.current.x, game.current.y), (4, 18))
        self.assertEqual(game.last_rotation_kick, 4)

    def test_hold_is_limited_until_the_piece_locks(self):
        game = TetrisGame(source=piece_source("I", "J", "L", "O", "S", "T", "Z"))

        self.assertTrue(game.hold(now=0.0))
        self.assertEqual(game.held, "I")
        self.assertEqual(game.current.kind, "J")
        self.assertFalse(game.hold(now=0.0))
        game.hard_drop(now=0.0)
        self.assertTrue(game.hold(now=0.0))
        self.assertEqual(game.current.kind, "I")
        self.assertEqual(game.held, "L")

    def test_soft_and_hard_drops_award_distance_points(self):
        game = TetrisGame(source=piece_source("I", "J"))

        self.assertTrue(game.soft_drop(now=0.0))
        self.assertEqual(game.score, 1)
        distance = game.hard_drop(now=0.0)

        self.assertGreater(distance, 0)
        self.assertEqual(game.score, 1 + distance * 2)
        self.assertEqual(game.statistics.pieces, 1)
        self.assertEqual(game.current.kind, "J")


class TimingTests(unittest.TestCase):
    def test_grounded_piece_locks_after_delay_not_immediately(self):
        game = TetrisGame(source=piece_source("O", "I"), now=0.0)
        game.current = Piece("O", x=3, y=20)

        self.assertFalse(game.advance(now=0.10))
        self.assertEqual(game.statistics.pieces, 0)
        self.assertFalse(game.advance(now=0.59))
        self.assertTrue(game.advance(now=0.61))
        self.assertEqual(game.statistics.pieces, 1)

    def test_pause_excludes_wall_clock_time_from_gravity(self):
        game = TetrisGame(source=piece_source("I"), now=0.0)
        start_y = game.current.y

        self.assertTrue(game.pause(now=0.0))
        self.assertFalse(game.advance(now=20.0))
        self.assertEqual(game.current.y, start_y)
        self.assertTrue(game.resume(now=20.0))
        self.assertTrue(game.advance(now=21.0))
        self.assertEqual(game.current.y, start_y + 1)

    def test_grounded_moves_cannot_reset_lock_delay_forever(self):
        game = TetrisGame(source=piece_source("O"), now=0.0)
        game.current = Piece("O", x=3, y=20)

        for index in range(MAX_LOCK_RESETS + 5):
            direction = -1 if index % 2 == 0 else 1
            game.move(direction, now=index * 0.01)

        self.assertEqual(game.lock_resets, MAX_LOCK_RESETS)

    def test_gravity_catches_up_by_at_most_the_board_height(self):
        game = TetrisGame(source=piece_source("I"), now=0.0)

        self.assertTrue(game.advance(now=1_000.0))

        self.assertLessEqual(game.current.y, BOARD_ROWS)
        self.assertLess(game.gravity_accumulator, game.gravity_interval)


class InvariantTests(unittest.TestCase):
    def test_long_deterministic_action_stream_preserves_engine_invariants(self):
        rng = random.Random(20260826)
        game = TetrisGame(rng=random.Random(17), now=0.0)
        now = 0.0
        actions = (
            lambda: game.move(-1, now=now),
            lambda: game.move(1, now=now),
            lambda: game.rotate(-1, now=now),
            lambda: game.rotate(1, now=now),
            lambda: game.soft_drop(now=now),
            lambda: game.hard_drop(now=now),
            lambda: game.hold(now=now),
            lambda: game.advance(now=now),
        )

        for _ in range(5_000):
            now += 0.05
            rng.choice(actions)()
            if game.game_over:
                game.reset(now=now)

            self.assertEqual(len(game.board), BOARD_ROWS)
            self.assertTrue(all(len(row) == BOARD_COLUMNS for row in game.board))
            self.assertTrue(
                all(cell is None or cell in PIECE_KINDS for row in game.board for cell in row)
            )
            self.assertTrue(game.can_place(game.current))
            self.assertEqual(len(game.next_pieces), 5)
            self.assertGreaterEqual(game.score, 0)
            self.assertGreaterEqual(game.lines, 0)


class ScoringTests(unittest.TestCase):
    def test_single_line_perfect_clear_and_level_progression(self):
        game = TetrisGame(source=piece_source("I", "O"))
        for x in range(BOARD_COLUMNS):
            if x not in {3, 4, 5, 6}:
                game.board[BOARD_ROWS - 1][x] = "J"
        game.current = Piece("I", rotation=0, x=3, y=20)
        game.lines = 9

        game.hard_drop(now=0.0)

        self.assertEqual(game.lines, 10)
        self.assertEqual(game.level, 2)
        self.assertEqual(game.last_clear_points, 900)
        self.assertIn("PERFECT CLEAR", game.last_clear)
        self.assertEqual(game.statistics.singles, 1)
        self.assertEqual(game.statistics.perfect_clears, 1)

    def test_back_to_back_tetrises_receive_chain_and_combo_bonuses(self):
        game = TetrisGame(source=piece_source("I"))

        fill_rows(game, range(BOARD_ROWS - 4, BOARD_ROWS), hole=4)
        game.current = Piece("I", rotation=1, x=2, y=BOARD_ROWS - 4)
        game.hard_drop(now=0.0)
        first = game.last_clear_points

        fill_rows(game, range(BOARD_ROWS - 4, BOARD_ROWS), hole=4)
        game.current = Piece("I", rotation=1, x=2, y=BOARD_ROWS - 4)
        game.hard_drop(now=0.0)

        self.assertEqual(first, 2_800)
        self.assertEqual(game.last_clear_points, 3_250)
        self.assertEqual(game.back_to_back, 2)
        self.assertEqual(game.combo, 1)
        self.assertEqual(game.statistics.tetrises, 2)
        self.assertIn("B2B TETRIS", game.last_clear)

    def test_three_corner_rotation_scores_a_full_t_spin(self):
        game = TetrisGame(source=piece_source("T", "I"))
        game.current = Piece("T", rotation=0, x=3, y=19)
        for x, y in ((3, 19), (5, 19), (3, 21)):
            game.board[y][x] = "J"
        game.last_action_was_rotation = True
        game.last_rotation_kick = 0

        game.hard_drop(now=0.0)

        self.assertEqual(game.last_clear, "T-SPIN")
        self.assertEqual(game.last_clear_points, 400)
        self.assertEqual(game.statistics.t_spins, 1)

    def test_three_corner_rotation_with_one_front_corner_scores_a_mini(self):
        game = TetrisGame(source=piece_source("T", "I"))
        game.current = Piece("T", rotation=0, x=3, y=19)
        for x, y in ((5, 19), (3, 21), (5, 21)):
            game.board[y][x] = "J"
        game.last_action_was_rotation = True
        game.last_rotation_kick = 0

        game.hard_drop(now=0.0)

        self.assertEqual(game.last_clear, "T-SPIN MINI")
        self.assertEqual(game.last_clear_points, 100)
        self.assertEqual(game.statistics.t_spins, 1)

    def test_an_ordinary_clear_breaks_back_to_back_but_an_empty_lock_does_not(self):
        game = TetrisGame(source=piece_source("I", "O"))
        fill_rows(game, range(BOARD_ROWS - 4, BOARD_ROWS), hole=4)
        game.current = Piece("I", rotation=1, x=2, y=BOARD_ROWS - 4)
        game.hard_drop(now=0.0)
        self.assertEqual(game.back_to_back, 1)

        game.current = Piece("O", x=0, y=20)
        game.hard_drop(now=0.0)
        self.assertEqual(game.back_to_back, 1)

        for x in range(BOARD_COLUMNS):
            if x not in {3, 4, 5, 6}:
                game.board[BOARD_ROWS - 1][x] = "J"
        game.current = Piece("I", rotation=0, x=3, y=20)
        game.hard_drop(now=0.0)
        self.assertEqual(game.back_to_back, 0)

    def test_line_clear_compacts_every_row_above_it(self):
        game = TetrisGame(source=piece_source("T"))
        game.board[BOARD_ROWS - 1] = ["Z"] * BOARD_COLUMNS
        game.board[BOARD_ROWS - 2][4] = "J"

        self.assertEqual(game._clear_lines(), 1)

        self.assertEqual(game.board[BOARD_ROWS - 1][4], "J")
        self.assertTrue(all(cell is None for cell in game.board[0]))

    def test_spawn_collision_ends_the_game(self):
        game = TetrisGame(source=piece_source("O", "J", "I"))
        game.current = Piece("O", x=3, y=20)
        game.board[2][3] = "Z"

        game.hard_drop(now=0.0)

        self.assertTrue(game.game_over)


if __name__ == "__main__":
    unittest.main()
