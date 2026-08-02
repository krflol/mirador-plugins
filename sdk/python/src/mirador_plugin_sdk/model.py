"""Typed values shared by plugin callbacks and full-frame snapshots."""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any


@dataclass(frozen=True, slots=True)
class Span:
    text: str
    fg: str | None = None
    bg: str | None = None
    bold: bool = False
    dim: bool = False
    italic: bool = False
    underlined: bool = False
    reversed: bool = False

    def to_wire(self) -> dict[str, Any]:
        value: dict[str, Any] = {"text": self.text}
        for name in ("fg", "bg"):
            item = getattr(self, name)
            if item is not None:
                value[name] = item
        for name in ("bold", "dim", "italic", "underlined", "reversed"):
            if getattr(self, name):
                value[name] = True
        return value


@dataclass(frozen=True, slots=True)
class Line:
    spans: Sequence[Span] = field(default_factory=tuple)

    @classmethod
    def text(cls, text: str, **style: Any) -> Line:
        return cls((Span(text, **style),))

    @classmethod
    def from_spans(cls, *spans: Span) -> Line:
        return cls(spans)

    def to_wire(self) -> dict[str, Any]:
        return {"spans": [span.to_wire() for span in self.spans]}


@dataclass(frozen=True, slots=True)
class Binding:
    key: str
    action: str
    primary: bool = False

    def to_wire(self) -> dict[str, Any]:
        return {
            "key": self.key,
            "action": self.action,
            "primary": self.primary,
        }


@dataclass(frozen=True, slots=True)
class InputPolicy:
    capture: bool = False
    keys: Sequence[str] = field(default_factory=tuple)
    interrupt: bool = False
    paste: bool = False
    mouse: bool = False

    def to_wire(self) -> dict[str, Any]:
        return {
            "capture": self.capture,
            "keys": list(self.keys),
            "interrupt": self.interrupt,
            "paste": self.paste,
            "mouse": self.mouse,
        }


@dataclass(frozen=True, slots=True)
class Cursor:
    column: int
    row: int
    visible: bool = True

    def to_wire(self) -> dict[str, Any]:
        return {
            "column": _u16("cursor column", self.column),
            "row": _u16("cursor row", self.row),
            "visible": self.visible,
        }


@dataclass(frozen=True, slots=True)
class Frame:
    lines: Sequence[Line] = field(default_factory=tuple)
    title: str | None = None
    counter: str | None = None
    bindings: Sequence[Binding] = field(default_factory=tuple)
    input: InputPolicy = field(default_factory=InputPolicy)
    cursor: Cursor | None = None

    @classmethod
    def text(cls, lines: Iterable[str], **values: Any) -> Frame:
        return cls(lines=tuple(Line.text(line) for line in lines), **values)

    def to_wire(self, revision: int) -> dict[str, Any]:
        value: dict[str, Any] = {
            "type": "frame",
            "revision": revision,
            "title": self.title,
            "counter": self.counter,
            "lines": [line.to_wire() for line in self.lines],
            "bindings": [binding.to_wire() for binding in self.bindings],
            "input": self.input.to_wire(),
            "cursor": self.cursor.to_wire() if self.cursor is not None else None,
        }
        return value


@dataclass(frozen=True, slots=True)
class KeyEvent:
    key: str
    code: str
    text: str | None
    modifiers: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class MouseEvent:
    kind: str
    button: str | None
    column: int
    row: int
    modifiers: tuple[str, ...]


def key_event(message: Mapping[str, Any]) -> KeyEvent:
    return KeyEvent(
        key=_string(message, "key"),
        code=_string(message, "code"),
        text=_optional_string(message, "text"),
        modifiers=_string_tuple(message, "modifiers"),
    )


def mouse_event(message: Mapping[str, Any]) -> MouseEvent:
    return MouseEvent(
        kind=_string(message, "kind"),
        button=_optional_string(message, "button"),
        column=_u16("mouse column", message.get("column")),
        row=_u16("mouse row", message.get("row")),
        modifiers=_string_tuple(message, "modifiers"),
    )


def _string(message: Mapping[str, Any], key: str) -> str:
    value = message.get(key)
    if not isinstance(value, str):
        raise ValueError(f"`{key}` must be a string")
    return value


def _optional_string(message: Mapping[str, Any], key: str) -> str | None:
    value = message.get(key)
    if value is not None and not isinstance(value, str):
        raise ValueError(f"`{key}` must be a string or null")
    return value


def _string_tuple(message: Mapping[str, Any], key: str) -> tuple[str, ...]:
    value = message.get(key, [])
    if not isinstance(value, list) or any(not isinstance(item, str) for item in value):
        raise ValueError(f"`{key}` must be an array of strings")
    return tuple(value)


def _u16(name: str, value: Any) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or not 0 <= value <= 65_535:
        raise ValueError(f"{name} must be an integer from 0 through 65535")
    return value
