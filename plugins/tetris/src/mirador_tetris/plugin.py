"""Mirador panel adapter for the deterministic Tetris engine."""

from __future__ import annotations

import random
import time
from collections.abc import Callable, Mapping
from typing import Any

from mirador_plugin_sdk import Binding, Frame, InputPolicy, KeyEvent, Line, Plugin, Span

from .engine import BOARD_COLUMNS, VISIBLE_ROWS, DisplayCell, PieceKind, PieceSource, TetrisGame
from .settings import Settings
from .state import Records, StateStore

MIN_COLUMNS = 28
MIN_ROWS = 15
FULL_HEIGHT_ROWS = VISIBLE_ROWS + 2

PIECE_COLORS: dict[PieceKind, str] = {
    "I": "ansi:14",
    "J": "ansi:12",
    "L": "#ff9f1c",
    "O": "ansi:11",
    "S": "ansi:10",
    "T": "ansi:13",
    "Z": "ansi:9",
}

ACTIVE_KEYS = (
    "Left",
    "Right",
    "Down",
    "Up",
    "Space",
    "z",
    "x",
    "c",
    "p",
    "Esc",
    "r",
    "h",
    "a",
    "d",
    "s",
)

Clock = Callable[[], float]


class TetrisPlugin(Plugin):
    title = "Tetris"
    refresh_ms = 50

    def __init__(
        self,
        *,
        clock: Clock = time.monotonic,
        rng: random.Random | None = None,
        source: PieceSource | None = None,
    ) -> None:
        super().__init__()
        self._clock = clock
        self._rng = rng
        self._source = source
        self._settings: Settings | None = None
        self._store: StateStore | None = None
        self._records = Records()
        self._game: TetrisGame | None = None
        self._columns = 80
        self._rows = 24
        self._manual_paused = False
        self._pause_reasons: set[str] = set()
        self._show_help = False
        self._observed_game_over = False

    @property
    def game(self) -> TetrisGame:
        if self._game is None:
            raise RuntimeError("Tetris plugin has not started")
        return self._game

    def on_start(self, config: Mapping[str, Any], cwd: str) -> None:
        self._settings = Settings.from_config(config, cwd)
        self._store = StateStore(self._settings.state_file)
        self._records = self._store.load()
        selected_rng = self._rng or random.Random(self._settings.seed)
        self._game = TetrisGame(
            start_level=self._settings.start_level,
            rng=selected_rng,
            source=self._source,
            now=self._clock(),
        )
        self._update_layout_pause()
        self._apply_pause_state()
        self._publish_frame()

    def on_resize(self, columns: int, rows: int) -> None:
        self._columns = columns
        self._rows = rows
        self._update_layout_pause()
        self._apply_pause_state()
        self._publish_frame()

    def on_focus(self, focused: bool) -> None:
        if focused:
            self._pause_reasons.discard("unfocused")
        else:
            self._pause_reasons.add("unfocused")
        self._apply_pause_state()
        self._publish_frame()

    def on_tick(self) -> None:
        if self.game.advance(now=self._clock()):
            self._observe_game_over()
            self._publish_frame()

    def on_key(self, event: KeyEvent) -> None:
        now = self._clock()
        key = event.key
        if key == "h":
            self._show_help = not self._show_help
            self._apply_pause_state()
        elif self._show_help and key == "Esc":
            self._show_help = False
            self._apply_pause_state()
        elif key == "r":
            self._record_current(completed=False)
            self.game.reset(now=now)
            self._manual_paused = False
            self._show_help = False
            self._observed_game_over = False
            self._apply_pause_state()
        elif key in {"p", "Esc"} and not self.game.game_over:
            self._manual_paused = not self._manual_paused
            self._apply_pause_state()
        elif not self.game.paused and not self.game.game_over:
            if key in {"Left", "a"}:
                self.game.move(-1, now=now)
            elif key in {"Right", "d"}:
                self.game.move(1, now=now)
            elif key in {"Down", "s"}:
                self.game.soft_drop(now=now)
            elif key in {"Up", "x"}:
                self.game.rotate(1, now=now)
            elif key == "z":
                self.game.rotate(-1, now=now)
            elif key == "Space":
                self.game.hard_drop(now=now)
            elif key == "c":
                self.game.hold(now=now)
        self._observe_game_over()
        # Every accepted passive key acknowledges Mirador's bounded input
        # barrier, even when the move itself was blocked by the stack or wall.
        self._publish_frame()

    def on_shutdown(self) -> None:
        if self._game is not None:
            self._record_current(completed=False)

    def _apply_pause_state(self) -> None:
        should_pause = self._manual_paused or self._show_help or bool(self._pause_reasons)
        if should_pause:
            self.game.pause(now=self._clock())
        else:
            self.game.resume(now=self._clock())

    def _update_layout_pause(self) -> None:
        if self._columns < MIN_COLUMNS or self._rows < MIN_ROWS:
            self._pause_reasons.add("panel too small")
        else:
            self._pause_reasons.discard("panel too small")

    def _observe_game_over(self) -> None:
        if not self.game.game_over or self._observed_game_over:
            return
        old_high = self._records.high_score
        self._record_current(completed=True)
        if (
            self.game.score > old_high
            and self._settings is not None
            and self._settings.watch_high_scores
        ):
            self.watch(f"new Tetris high score: {self.game.score:,}")
        self._observed_game_over = True

    def _record_current(self, *, completed: bool) -> None:
        next_records = Records(
            high_score=max(self._records.high_score, self.game.score),
            best_lines=max(self._records.best_lines, self.game.lines),
            best_level=max(self._records.best_level, self.game.level),
            games_played=self._records.games_played + int(completed),
        )
        if next_records == self._records:
            return
        self._records = next_records
        if self._store is not None:
            try:
                self._store.save(next_records)
            except (OSError, ValueError) as error:
                self.log(f"could not save Tetris records: {error}")

    def _publish_frame(self) -> None:
        self.publish(self._snapshot())

    def _snapshot(self) -> Frame:
        if self._show_help:
            return self._help_frame()
        if self._columns < MIN_COLUMNS or self._rows < MIN_ROWS:
            return self._small_frame()

        cell_width = 2 if self._columns >= 38 else 1
        board_width = BOARD_COLUMNS * cell_width
        board_total = board_width + 2
        side_width = max(0, self._columns - board_total - 2)
        grid = self.game.display_grid(
            show_ghost=self._settings.show_ghost if self._settings else True
        )
        board_rows = _render_board_rows(
            grid,
            cell_width,
            compact=self._rows < FULL_HEIGHT_ROWS,
        )
        side = self._side_text(len(board_rows))
        lines: list[Line] = [
            Line(
                (
                    Span("┌" + "─" * board_width + "┐", fg="theme:border", bold=True),
                    *_side_spans("", side_width),
                )
            )
        ]
        overlay = self._overlay_lines(board_width, len(board_rows))
        for row_index, rendered_spans in enumerate(board_rows):
            board_spans: tuple[Span, ...]
            if row_index in overlay:
                board_spans = (Span(overlay[row_index], fg="theme:accent", bold=True),)
            else:
                board_spans = rendered_spans
            lines.append(
                Line(
                    (
                        Span("│", fg="theme:border"),
                        *board_spans,
                        Span("│", fg="theme:border"),
                        *_side_spans(side[row_index], side_width),
                    )
                )
            )
        lines.append(
            Line(
                (
                    Span("└" + "─" * board_width + "┘", fg="theme:border", bold=True),
                    *_side_spans("", side_width),
                )
            )
        )
        return Frame(
            title="Tetris",
            counter=self._counter(),
            lines=tuple(lines),
            bindings=self._bindings(),
            input=InputPolicy(keys=self._input_keys()),
        )

    def _side_text(self, render_rows: int) -> list[str]:
        high = max(self._records.high_score, self.game.score)
        combo = f"COMBO ×{self.game.combo + 1}" if self.game.combo >= 0 else ""
        b2b = f"B2B ×{self.game.back_to_back}" if self.game.back_to_back else ""
        next_pieces = " ".join(self.game.next_pieces)
        if render_rows < VISIBLE_ROWS:
            chain = " ".join(part for part in (combo, b2b) if part)
            return [
                f"SCORE {self.game.score:,}",
                f"HIGH {high:,}",
                f"LEVEL {self.game.level}",
                f"LINES {self.game.lines}",
                chain,
                f"HOLD {self.game.held or '—'}",
                "NEXT",
                next_pieces,
                self.game.last_clear,
                "h help",
            ]
        values = ["" for _ in range(VISIBLE_ROWS)]
        values[0] = "SCORE"
        values[1] = f"{self.game.score:,}"
        values[2] = "HIGH"
        values[3] = f"{high:,}"
        values[5] = f"LEVEL  {self.game.level}"
        values[6] = f"LINES  {self.game.lines}"
        values[7] = combo
        values[8] = b2b
        values[10] = "HOLD"
        values[11] = self.game.held or "—"
        values[13] = "NEXT"
        values[14] = next_pieces
        values[16] = self.game.last_clear
        values[17] = f"+{self.game.last_clear_points:,}" if self.game.last_clear_points else ""
        values[19] = "h  help"
        return values

    def _overlay_lines(self, board_width: int, render_rows: int) -> dict[int, str]:
        first_row = max(0, (render_rows - 2) // 2)
        if self.game.game_over:
            return {
                first_row: _center("GAME OVER", board_width),
                first_row + 1: _center("r restart", board_width),
            }
        if self.game.paused:
            reason = next(iter(sorted(self._pause_reasons)), "manual")
            return {
                first_row: _center("PAUSED", board_width),
                first_row + 1: _center(reason, board_width),
            }
        return {}

    def _counter(self) -> str:
        if self.game.game_over:
            return f"game over · {self.game.score:,}"
        if self.game.paused:
            return "paused"
        return f"{self.game.score:,} · level {self.game.level} · {self.game.lines} lines"

    def _input_keys(self) -> tuple[str, ...]:
        if self._show_help:
            return ("h", "Esc", "r")
        if "panel too small" in self._pause_reasons:
            return ("h", "r")
        if self.game.game_over:
            return ("r", "h")
        if self.game.paused:
            return ("p", "Esc", "r", "h")
        return ACTIVE_KEYS

    def _bindings(self) -> tuple[Binding, ...]:
        if self._show_help:
            return (Binding("h / Esc", "close help", True), Binding("r", "restart"))
        if self.game.game_over:
            return (Binding("r", "restart", True), Binding("h", "help"))
        if self.game.paused:
            return (
                Binding("p / Esc", "resume", True),
                Binding("r", "restart"),
                Binding("h", "help"),
            )
        return (
            Binding("← / →", "move", True),
            Binding("↑ / z", "rotate"),
            Binding("↓", "soft drop"),
            Binding("Space", "hard drop"),
            Binding("c", "hold"),
            Binding("p", "pause"),
            Binding("h", "help"),
        )

    def _help_frame(self) -> Frame:
        lines = (
            Line.text("TETRIS CONTROLS", fg="theme:title", bold=True),
            _help_line("← → / a d", "move"),
            _help_line("↓ / s", "soft drop"),
            _help_line("Space", "hard drop"),
            _help_line("↑ / x", "rotate CW"),
            _help_line("z", "rotate CCW"),
            _help_line("c", "hold / swap"),
            _help_line("p / Esc", "pause"),
            _help_line("r", "restart"),
            _help_line("h / Esc", "close help"),
            Line.text(""),
            Line.text("7-bag · SRS · ghost · hold", fg="theme:muted"),
            Line.text("combos · B2B · T-spins", fg="theme:muted"),
            Line.text("Ctrl+C always exits Mirador", fg="theme:muted"),
        )
        return Frame(
            title="Tetris · Help",
            counter="paused",
            lines=lines,
            bindings=self._bindings(),
            input=InputPolicy(keys=self._input_keys()),
        )

    def _small_frame(self) -> Frame:
        lines = (
            Line.text("Tetris is paused", fg="theme:warning", bold=True),
            Line.text(""),
            Line.text(f"Panel: {self._columns} × {self._rows}", fg="theme:text"),
            Line.text(f"Needed: at least {MIN_COLUMNS} × {MIN_ROWS}", fg="theme:muted"),
            Line.text("Resize this panel with Mirador's layout controls.", fg="theme:muted"),
        )
        return Frame(
            title="Tetris",
            counter="panel too small",
            lines=lines,
            bindings=(Binding("h", "help"), Binding("r", "restart")),
            input=InputPolicy(keys=self._input_keys()),
        )


def _cell_span(cell: tuple[PieceKind | None, bool], width: int) -> Span:
    kind, ghost = cell
    if kind is None:
        return Span("·" if width == 1 else " ·", fg="theme:track", dim=True)
    token = "░" * width if ghost else "█" * width
    return Span(token, fg=PIECE_COLORS[kind], bold=not ghost, dim=ghost)


def _render_board_rows(
    grid: list[list[DisplayCell]],
    width: int,
    *,
    compact: bool,
) -> list[tuple[Span, ...]]:
    if not compact:
        return [tuple(_cell_span(cell, width) for cell in row) for row in grid]
    return [
        tuple(
            _half_block_span(upper_cell, lower_cell, width)
            for upper_cell, lower_cell in zip(grid[index], grid[index + 1], strict=True)
        )
        for index in range(0, len(grid), 2)
    ]


def _half_block_span(upper: DisplayCell, lower: DisplayCell, width: int) -> Span:
    upper_kind, upper_ghost = upper
    lower_kind, lower_ghost = lower
    if upper_kind is None:
        if lower_kind is None:
            return _cell_span((None, False), width)
        return Span(
            "▄" * width,
            fg=PIECE_COLORS[lower_kind],
            bold=not lower_ghost,
            dim=lower_ghost,
        )
    if lower_kind is None:
        return Span(
            "▀" * width,
            fg=PIECE_COLORS[upper_kind],
            bold=not upper_ghost,
            dim=upper_ghost,
        )
    if upper_kind == lower_kind and upper_ghost == lower_ghost:
        return Span(
            "█" * width,
            fg=PIECE_COLORS[upper_kind],
            bold=not upper_ghost,
            dim=upper_ghost,
        )
    return Span(
        "▀" * width,
        fg=_half_colour(upper),
        bg=_half_colour(lower),
        bold=not upper_ghost and not lower_ghost,
        dim=upper_ghost and lower_ghost,
    )


def _half_colour(cell: DisplayCell) -> str:
    kind, ghost = cell
    if kind is None:
        raise ValueError("a half-block colour requires a tetromino")
    return "theme:track" if ghost else PIECE_COLORS[kind]


def _side_spans(text: str, width: int) -> tuple[Span, ...]:
    if width <= 0:
        return ()
    selected = _fit(text, width)
    colour = (
        "theme:accent" if text and (text[0].isdigit() or text.startswith("+")) else "theme:text"
    )
    return (
        Span("  ", fg="theme:muted"),
        Span(
            selected,
            fg=colour,
            bold=any(text.startswith(label) for label in ("SCORE", "HIGH", "HOLD", "NEXT")),
        ),
    )


def _fit(text: str, width: int) -> str:
    if len(text) <= width:
        return text
    if width <= 1:
        return text[:width]
    return text[: width - 1] + "…"


def _center(text: str, width: int) -> str:
    return _fit(text, width).center(width)


def _help_line(key: str, action: str) -> Line:
    return Line((Span(f"{key:<16}", fg="theme:key", bold=True), Span(action, fg="theme:text")))
