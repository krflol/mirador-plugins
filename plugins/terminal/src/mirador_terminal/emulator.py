"""VT screen model and conversion to SDK-native styled lines."""

from __future__ import annotations

import re
from collections.abc import Callable

import pyte
from mirador_plugin_sdk import Cursor, Line, Span

APPLICATION_CURSOR_MODE = 1 << 5
BRACKETED_PASTE_MODE = 2004 << 5
QUERY = re.compile(r"\x1b\[(?:5n|6n|\?6n|0?c|>0?c|18t)")

ANSI = {
    "black": 0,
    "red": 1,
    "green": 2,
    "brown": 3,
    "blue": 4,
    "magenta": 5,
    "cyan": 6,
    "white": 7,
    "brightblack": 8,
    "brightred": 9,
    "brightgreen": 10,
    "brightbrown": 11,
    "brightblue": 12,
    "brightmagenta": 13,
    "brightcyan": 14,
    "brightwhite": 15,
}


class PluginScreen(pyte.HistoryScreen):
    def __init__(
        self,
        columns: int,
        lines: int,
        history: int,
        reply: Callable[[str], None],
    ) -> None:
        self._reply = reply
        super().__init__(columns, lines, history=history)

    def write_process_input(self, data: str) -> None:
        # pyte calls this for device-status and cursor-position reports. The
        # parser is incremental, so queries split across PTY reads still work.
        self._reply(data)


class Emulator:
    def __init__(self, columns: int = 80, rows: int = 24, history: int = 2_000) -> None:
        # pyte's parser handles complete queries, but 0.8.2 does not call its
        # reply hook when a CSI query crosses two feed() calls. PTY reads have
        # arbitrary boundaries, so an incremental raw-query tail is required.
        self._query_tail = ""
        self.screen = PluginScreen(columns, rows, history, lambda _response: None)
        self.stream = pyte.Stream(self.screen)

    @property
    def application_cursor(self) -> bool:
        return APPLICATION_CURSOR_MODE in self.screen.mode

    @property
    def bracketed_paste(self) -> bool:
        return BRACKETED_PASTE_MODE in self.screen.mode

    @property
    def title(self) -> str:
        return self.screen.title or "Terminal"

    def feed(self, text: str) -> list[str]:
        previous = self._query_tail
        combined = previous + text
        self.stream.feed(text)
        responses: list[str] = []
        for match in QUERY.finditer(combined):
            if match.end() <= len(previous):
                continue
            sequence = match.group()
            if sequence.endswith("5n"):
                responses.append("\x1b[0n")
            elif sequence.endswith("?6n"):
                responses.append(f"\x1b[?{self.screen.cursor.y + 1};{self.screen.cursor.x + 1}R")
            elif sequence.endswith("6n"):
                responses.append(f"\x1b[{self.screen.cursor.y + 1};{self.screen.cursor.x + 1}R")
            elif sequence.endswith("18t"):
                responses.append(f"\x1b[8;{self.screen.lines};{self.screen.columns}t")
            elif "[>" in sequence:
                responses.append("\x1b[>0;100;0c")
            else:
                responses.append("\x1b[?1;2c")
        self._query_tail = combined[-16:]
        return responses

    def resize(self, columns: int, rows: int) -> None:
        self.screen.resize(lines=rows, columns=columns)

    def scroll(self, pages: int) -> None:
        method = self.screen.prev_page if pages < 0 else self.screen.next_page
        for _ in range(abs(pages)):
            method()

    def lines(self) -> tuple[Line, ...]:
        rendered: list[Line] = []
        for row in range(self.screen.lines):
            spans: list[Span] = []
            previous: tuple[object, ...] | None = None
            text = ""
            for column in range(self.screen.columns):
                character = self.screen.buffer[row][column]
                style = (
                    _color(character.fg),
                    _color(character.bg),
                    character.bold,
                    character.italics,
                    character.underscore,
                    character.reverse,
                )
                if previous is not None and style != previous:
                    spans.append(_span(text, previous))
                    text = ""
                text += character.data or " "
                previous = style
            if previous is not None:
                spans.append(_span(text, previous))
            rendered.append(Line(tuple(spans)))
        return tuple(rendered)

    def cursor(self, *, active: bool) -> Cursor | None:
        at_bottom = self.screen.history.position == self.screen.history.size
        if not active or self.screen.cursor.hidden or not at_bottom:
            return None
        return Cursor(self.screen.cursor.x, self.screen.cursor.y)


def _span(text: str, style: tuple[object, ...]) -> Span:
    fg, bg, bold, italic, underlined, reversed_ = style
    return Span(
        text,
        fg=fg if isinstance(fg, str) else None,
        bg=bg if isinstance(bg, str) else None,
        bold=bool(bold),
        italic=bool(italic),
        underlined=bool(underlined),
        reversed=bool(reversed_),
    )


def _color(value: object) -> str:
    if value == "default":
        return "default"
    if isinstance(value, int) and 0 <= value <= 255:
        return f"ansi:{value}"
    raw = str(value).lower()
    if raw in ANSI:
        return f"ansi:{ANSI[raw]}"
    if len(raw) == 6 and all(character in "0123456789abcdef" for character in raw):
        return f"#{raw}"
    return "default"
