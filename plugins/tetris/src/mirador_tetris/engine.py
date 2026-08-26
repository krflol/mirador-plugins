"""Deterministic guideline-style Tetris engine with no rendering dependencies."""

from __future__ import annotations

import random
from collections import deque
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Literal

BOARD_COLUMNS = 10
BOARD_ROWS = 22
VISIBLE_TOP = 2
VISIBLE_ROWS = BOARD_ROWS - VISIBLE_TOP
PREVIEW_COUNT = 5
LOCK_DELAY_SECONDS = 0.5
MAX_LOCK_RESETS = 15

PieceKind = Literal["I", "J", "L", "O", "S", "T", "Z"]
Cell = PieceKind | None
DisplayCell = tuple[Cell, bool]
Coordinate = tuple[int, int]
PieceSource = Callable[[], PieceKind]

PIECE_KINDS: tuple[PieceKind, ...] = ("I", "J", "L", "O", "S", "T", "Z")


def _rotations(spawn: Sequence[Coordinate]) -> tuple[tuple[Coordinate, ...], ...]:
    states: list[tuple[Coordinate, ...]] = [tuple(spawn)]
    for _ in range(3):
        states.append(tuple(sorted((2 - y, x) for x, y in states[-1])))
    return tuple(states)


SHAPES: dict[PieceKind, tuple[tuple[Coordinate, ...], ...]] = {
    "I": (
        ((0, 1), (1, 1), (2, 1), (3, 1)),
        ((2, 0), (2, 1), (2, 2), (2, 3)),
        ((0, 2), (1, 2), (2, 2), (3, 2)),
        ((1, 0), (1, 1), (1, 2), (1, 3)),
    ),
    "J": _rotations(((0, 0), (0, 1), (1, 1), (2, 1))),
    "L": _rotations(((2, 0), (0, 1), (1, 1), (2, 1))),
    "O": (((1, 0), (2, 0), (1, 1), (2, 1)),) * 4,
    "S": _rotations(((1, 0), (2, 0), (0, 1), (1, 1))),
    "T": _rotations(((1, 0), (0, 1), (1, 1), (2, 1))),
    "Z": _rotations(((0, 0), (1, 0), (1, 1), (2, 1))),
}

# Super Rotation System kick data with positive y pointing down the screen.
JLSTZ_KICKS: dict[tuple[int, int], tuple[Coordinate, ...]] = {
    (0, 1): ((0, 0), (-1, 0), (-1, -1), (0, 2), (-1, 2)),
    (1, 0): ((0, 0), (1, 0), (1, 1), (0, -2), (1, -2)),
    (1, 2): ((0, 0), (1, 0), (1, 1), (0, -2), (1, -2)),
    (2, 1): ((0, 0), (-1, 0), (-1, -1), (0, 2), (-1, 2)),
    (2, 3): ((0, 0), (1, 0), (1, -1), (0, 2), (1, 2)),
    (3, 2): ((0, 0), (-1, 0), (-1, 1), (0, -2), (-1, -2)),
    (3, 0): ((0, 0), (-1, 0), (-1, 1), (0, -2), (-1, -2)),
    (0, 3): ((0, 0), (1, 0), (1, -1), (0, 2), (1, 2)),
}

I_KICKS: dict[tuple[int, int], tuple[Coordinate, ...]] = {
    (0, 1): ((0, 0), (-2, 0), (1, 0), (-2, 1), (1, -2)),
    (1, 0): ((0, 0), (2, 0), (-1, 0), (2, -1), (-1, 2)),
    (1, 2): ((0, 0), (-1, 0), (2, 0), (-1, -2), (2, 1)),
    (2, 1): ((0, 0), (1, 0), (-2, 0), (1, 2), (-2, -1)),
    (2, 3): ((0, 0), (2, 0), (-1, 0), (2, -1), (-1, 2)),
    (3, 2): ((0, 0), (-2, 0), (1, 0), (-2, 1), (1, -2)),
    (3, 0): ((0, 0), (1, 0), (-2, 0), (1, 2), (-2, -1)),
    (0, 3): ((0, 0), (-1, 0), (2, 0), (-1, -2), (2, 1)),
}


@dataclass(slots=True)
class Piece:
    kind: PieceKind
    rotation: int = 0
    x: int = 3
    y: int = 1


@dataclass(slots=True)
class Statistics:
    pieces: int = 0
    singles: int = 0
    doubles: int = 0
    triples: int = 0
    tetrises: int = 0
    t_spins: int = 0
    perfect_clears: int = 0
    max_combo: int = 0


class SevenBag:
    """Produce each tetromino exactly once before reshuffling."""

    def __init__(self, rng: random.Random | None = None) -> None:
        self._rng = rng or random.Random()
        self._bag: list[PieceKind] = []

    def take(self) -> PieceKind:
        if not self._bag:
            self._bag = list(PIECE_KINDS)
            self._rng.shuffle(self._bag)
        return self._bag.pop()


class TetrisGame:
    """One marathon game; callers provide monotonic timestamps for timing."""

    def __init__(
        self,
        *,
        start_level: int = 1,
        rng: random.Random | None = None,
        source: PieceSource | None = None,
        now: float = 0.0,
    ) -> None:
        if not 1 <= start_level <= 20:
            raise ValueError("start level must be from 1 through 20")
        self.start_level = start_level
        self._source = source or SevenBag(rng).take
        self.board: list[list[Cell]] = []
        self.queue: deque[PieceKind] = deque()
        self.current = Piece("T")
        self.held: PieceKind | None = None
        self.hold_used = False
        self.score = 0
        self.lines = 0
        self.level = start_level
        self.combo = -1
        self.back_to_back = 0
        self.last_clear = ""
        self.last_clear_points = 0
        self.statistics = Statistics()
        self.paused = False
        self.game_over = False
        self.grounded_since: float | None = None
        self.lock_resets = 0
        self.last_update = now
        self.gravity_accumulator = 0.0
        self.last_action_was_rotation = False
        self.last_rotation_kick = 0
        self.reset(now=now)

    def reset(self, *, now: float) -> None:
        self.board = [[None for _ in range(BOARD_COLUMNS)] for _ in range(BOARD_ROWS)]
        self.queue.clear()
        self.held = None
        self.hold_used = False
        self.score = 0
        self.lines = 0
        self.level = self.start_level
        self.combo = -1
        self.back_to_back = 0
        self.last_clear = ""
        self.last_clear_points = 0
        self.statistics = Statistics()
        self.paused = False
        self.game_over = False
        self.grounded_since = None
        self.lock_resets = 0
        self.last_update = now
        self.gravity_accumulator = 0.0
        self.last_action_was_rotation = False
        self.last_rotation_kick = 0
        self._fill_queue()
        self.current = self._new_piece(self._take_next())
        if not self.can_place(self.current):
            self.game_over = True

    @property
    def next_pieces(self) -> tuple[PieceKind, ...]:
        self._fill_queue()
        return tuple(list(self.queue)[:PREVIEW_COUNT])

    @property
    def gravity_interval(self) -> float:
        base = max(0.1, 0.8 - (self.level - 1) * 0.007)
        return max(0.02, base ** (self.level - 1))

    def cells(self, piece: Piece | None = None) -> tuple[Coordinate, ...]:
        selected = self.current if piece is None else piece
        return tuple(
            (selected.x + x, selected.y + y) for x, y in SHAPES[selected.kind][selected.rotation]
        )

    def can_place(self, piece: Piece) -> bool:
        for x, y in self.cells(piece):
            if not 0 <= x < BOARD_COLUMNS or not 0 <= y < BOARD_ROWS:
                return False
            if self.board[y][x] is not None:
                return False
        return True

    def is_grounded(self) -> bool:
        candidate = Piece(
            self.current.kind,
            self.current.rotation,
            self.current.x,
            self.current.y + 1,
        )
        return not self.can_place(candidate)

    def ghost_y(self) -> int:
        candidate = Piece(
            self.current.kind,
            self.current.rotation,
            self.current.x,
            self.current.y,
        )
        while True:
            lowered = Piece(candidate.kind, candidate.rotation, candidate.x, candidate.y + 1)
            if not self.can_place(lowered):
                return candidate.y
            candidate = lowered

    def display_grid(self, *, show_ghost: bool = True) -> list[list[DisplayCell]]:
        grid: list[list[DisplayCell]] = [
            [(self.board[y][x], False) for x in range(BOARD_COLUMNS)]
            for y in range(VISIBLE_TOP, BOARD_ROWS)
        ]
        if self.game_over:
            return grid
        if show_ghost:
            ghost = Piece(
                self.current.kind,
                self.current.rotation,
                self.current.x,
                self.ghost_y(),
            )
            if ghost.y != self.current.y:
                for x, y in self.cells(ghost):
                    if y >= VISIBLE_TOP and grid[y - VISIBLE_TOP][x][0] is None:
                        grid[y - VISIBLE_TOP][x] = (ghost.kind, True)
        for x, y in self.cells():
            if y >= VISIBLE_TOP:
                grid[y - VISIBLE_TOP][x] = (self.current.kind, False)
        return grid

    def pause(self, *, now: float) -> bool:
        if self.paused or self.game_over:
            return False
        self.paused = True
        self.last_update = now
        return True

    def resume(self, *, now: float) -> bool:
        if not self.paused or self.game_over:
            return False
        self.paused = False
        self.last_update = now
        self.gravity_accumulator = 0.0
        return True

    def move(self, dx: int, *, now: float) -> bool:
        if not self._accepts_gameplay() or dx not in {-1, 1}:
            return False
        was_grounded = self.is_grounded()
        candidate = Piece(
            self.current.kind,
            self.current.rotation,
            self.current.x + dx,
            self.current.y,
        )
        if not self.can_place(candidate):
            return False
        self.current = candidate
        self.last_action_was_rotation = False
        self._after_manual_transform(was_grounded, now)
        return True

    def rotate(self, direction: int, *, now: float) -> bool:
        if not self._accepts_gameplay() or direction not in {-1, 1}:
            return False
        was_grounded = self.is_grounded()
        old_rotation = self.current.rotation
        new_rotation = (old_rotation + direction) % 4
        kicks = I_KICKS if self.current.kind == "I" else JLSTZ_KICKS
        candidates = ((0, 0),) if self.current.kind == "O" else kicks[(old_rotation, new_rotation)]
        for index, (dx, dy) in enumerate(candidates):
            candidate = Piece(
                self.current.kind,
                new_rotation,
                self.current.x + dx,
                self.current.y + dy,
            )
            if not self.can_place(candidate):
                continue
            self.current = candidate
            self.last_action_was_rotation = True
            self.last_rotation_kick = index
            self._after_manual_transform(was_grounded, now)
            return True
        return False

    def soft_drop(self, *, now: float) -> bool:
        if not self._accepts_gameplay():
            return False
        return self._step_down(now=now, score_drop=True)

    def hard_drop(self, *, now: float) -> int:
        if not self._accepts_gameplay():
            return 0
        destination = self.ghost_y()
        distance = destination - self.current.y
        self.current.y = destination
        self.score += distance * 2
        if distance:
            self.last_action_was_rotation = False
        self._lock(now=now)
        return distance

    def hold(self, *, now: float) -> bool:
        if not self._accepts_gameplay() or self.hold_used:
            return False
        outgoing = self.current.kind
        incoming = self.held
        self.held = outgoing
        self.current = self._new_piece(self._take_next() if incoming is None else incoming)
        self.hold_used = True
        self._reset_piece_timing(now)
        if not self.can_place(self.current):
            self.game_over = True
        return True

    def advance(self, *, now: float) -> bool:
        if self.paused or self.game_over:
            self.last_update = now
            return False
        elapsed = max(0.0, min(1.0, now - self.last_update))
        self.last_update = now
        self.gravity_accumulator += elapsed
        changed = False
        interval = self.gravity_interval
        steps = 0
        while self.gravity_accumulator >= interval and steps < BOARD_ROWS:
            self.gravity_accumulator -= interval
            steps += 1
            if not self._step_down(now=now, score_drop=False):
                break
            changed = True
        if self.is_grounded():
            if self.grounded_since is None:
                self.grounded_since = now
            if now - self.grounded_since >= LOCK_DELAY_SECONDS:
                self._lock(now=now)
                changed = True
        else:
            self.grounded_since = None
        return changed

    def _accepts_gameplay(self) -> bool:
        return not self.paused and not self.game_over

    def _fill_queue(self) -> None:
        while len(self.queue) < PREVIEW_COUNT + 1:
            kind = self._source()
            if kind not in PIECE_KINDS:
                raise ValueError(f"piece source returned unknown tetromino {kind!r}")
            self.queue.append(kind)

    def _take_next(self) -> PieceKind:
        self._fill_queue()
        selected = self.queue.popleft()
        self._fill_queue()
        return selected

    @staticmethod
    def _new_piece(kind: PieceKind) -> Piece:
        return Piece(kind=kind)

    def _after_manual_transform(self, was_grounded: bool, now: float) -> None:
        grounded = self.is_grounded()
        if was_grounded and self.lock_resets < MAX_LOCK_RESETS:
            self.lock_resets += 1
            self.grounded_since = now if grounded else None
        elif not grounded:
            self.grounded_since = None
        elif self.grounded_since is None:
            self.grounded_since = now

    def _step_down(self, *, now: float, score_drop: bool) -> bool:
        candidate = Piece(
            self.current.kind,
            self.current.rotation,
            self.current.x,
            self.current.y + 1,
        )
        if not self.can_place(candidate):
            if self.grounded_since is None:
                self.grounded_since = now
            return False
        self.current = candidate
        self.last_action_was_rotation = False
        if score_drop:
            self.score += 1
        self.grounded_since = now if self.is_grounded() else None
        return True

    def _lock(self, *, now: float) -> None:
        spin = self._t_spin_kind()
        for x, y in self.cells():
            self.board[y][x] = self.current.kind
        cleared = self._clear_lines()
        perfect_clear = bool(cleared) and all(cell is None for row in self.board for cell in row)
        self._apply_clear_score(cleared, spin, perfect_clear)
        self.statistics.pieces += 1
        self.hold_used = False
        self.current = self._new_piece(self._take_next())
        self._reset_piece_timing(now)
        if not self.can_place(self.current):
            self.game_over = True

    def _clear_lines(self) -> int:
        full = [
            index for index, row in enumerate(self.board) if all(cell is not None for cell in row)
        ]
        for index in reversed(full):
            del self.board[index]
        for _ in full:
            self.board.insert(0, [None for _ in range(BOARD_COLUMNS)])
        return len(full)

    def _t_spin_kind(self) -> str | None:
        if self.current.kind != "T" or not self.last_action_was_rotation:
            return None
        pivot_x = self.current.x + 1
        pivot_y = self.current.y + 1
        corners = {
            "nw": self._occupied_or_wall(pivot_x - 1, pivot_y - 1),
            "ne": self._occupied_or_wall(pivot_x + 1, pivot_y - 1),
            "sw": self._occupied_or_wall(pivot_x - 1, pivot_y + 1),
            "se": self._occupied_or_wall(pivot_x + 1, pivot_y + 1),
        }
        if sum(corners.values()) < 3:
            return None
        fronts = {
            0: ("nw", "ne"),
            1: ("ne", "se"),
            2: ("sw", "se"),
            3: ("nw", "sw"),
        }[self.current.rotation]
        if all(corners[name] for name in fronts) or self.last_rotation_kick == 4:
            return "full"
        return "mini"

    def _occupied_or_wall(self, x: int, y: int) -> bool:
        if not 0 <= x < BOARD_COLUMNS or not 0 <= y < BOARD_ROWS:
            return True
        return self.board[y][x] is not None

    def _apply_clear_score(self, cleared: int, spin: str | None, perfect_clear: bool) -> None:
        level = self.level
        if spin == "full":
            base = {0: 400, 1: 800, 2: 1_200, 3: 1_600}.get(cleared, 0)
            label = (
                "T-SPIN" if not cleared else f"T-SPIN {('SINGLE', 'DOUBLE', 'TRIPLE')[cleared - 1]}"
            )
            self.statistics.t_spins += 1
        elif spin == "mini":
            base = {0: 100, 1: 200, 2: 400}.get(cleared, 0)
            label = (
                "T-SPIN MINI" if not cleared else f"T-SPIN MINI {('SINGLE', 'DOUBLE')[cleared - 1]}"
            )
            self.statistics.t_spins += 1
        else:
            base = (0, 100, 300, 500, 800)[cleared]
            label = ("", "SINGLE", "DOUBLE", "TRIPLE", "TETRIS")[cleared]

        difficult = cleared == 4 or (spin is not None and cleared > 0)
        points = base * level
        if difficult and self.back_to_back:
            points = points * 3 // 2
            label = f"B2B {label}"

        if cleared:
            self.combo += 1
            if self.combo > 0:
                points += 50 * self.combo * level
            if difficult:
                self.back_to_back += 1
            else:
                self.back_to_back = 0
        else:
            self.combo = -1

        if perfect_clear:
            points += (0, 800, 1_200, 1_800, 2_000)[cleared] * level
            label = f"{label} · PERFECT CLEAR"
            self.statistics.perfect_clears += 1

        if cleared == 1:
            self.statistics.singles += 1
        elif cleared == 2:
            self.statistics.doubles += 1
        elif cleared == 3:
            self.statistics.triples += 1
        elif cleared == 4:
            self.statistics.tetrises += 1

        self.score += points
        self.lines += cleared
        self.level = self.start_level + self.lines // 10
        self.statistics.max_combo = max(self.statistics.max_combo, self.combo + 1)
        self.last_clear = label
        self.last_clear_points = points

    def _reset_piece_timing(self, now: float) -> None:
        self.grounded_since = None
        self.lock_resets = 0
        self.last_action_was_rotation = False
        self.last_rotation_kick = 0
        self.gravity_accumulator = 0.0
        self.last_update = now
