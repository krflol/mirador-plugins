"""Translate Mirador's stable key vocabulary to xterm input sequences."""

from __future__ import annotations

from mirador_plugin_sdk import KeyEvent


def encode_key(event: KeyEvent, *, application_cursor: bool = False) -> str | None:
    modifiers = set(event.modifiers)
    code = event.code

    if code == "char" and event.text is not None:
        character = event.text
        if "Ctrl" in modifiers:
            lower = character.lower()
            if "a" <= lower <= "z":
                value = chr(ord(lower) - ord("a") + 1)
            elif character in (" ", "@", "2"):
                value = "\x00"
            elif character == "[":
                value = "\x1b"
            elif character == "\\":
                value = "\x1c"
            elif character == "]":
                value = "\x1d"
            elif character in ("^", "6"):
                value = "\x1e"
            elif character in ("_", "-"):
                value = "\x1f"
            else:
                value = character
        else:
            value = character
        return ("\x1b" if "Alt" in modifiers else "") + value

    simple = {
        "enter": "\r",
        "backspace": "\x7f",
        "tab": "\t",
        "backtab": "\x1b[Z",
        "esc": "\x1b",
    }
    if code in simple:
        return simple[code]

    final = {
        "up": "A",
        "down": "B",
        "right": "C",
        "left": "D",
        "home": "H",
        "end": "F",
    }.get(code)
    if final is not None:
        modifier = _xterm_modifier(modifiers)
        if modifier > 1:
            return f"\x1b[1;{modifier}{final}"
        if application_cursor and code in {"up", "down", "right", "left"}:
            return f"\x1bO{final}"
        return f"\x1b[{final}"

    tilde = {
        "insert": 2,
        "delete": 3,
        "pageup": 5,
        "pagedown": 6,
        "f5": 15,
        "f6": 17,
        "f7": 18,
        "f8": 19,
        "f9": 20,
        "f10": 21,
        "f11": 23,
        "f12": 24,
    }.get(code)
    if tilde is not None:
        modifier = _xterm_modifier(modifiers)
        suffix = f";{modifier}" if modifier > 1 else ""
        return f"\x1b[{tilde}{suffix}~"

    function = {"f1": "P", "f2": "Q", "f3": "R", "f4": "S"}.get(code)
    if function is not None:
        modifier = _xterm_modifier(modifiers)
        if modifier > 1:
            return f"\x1b[1;{modifier}{function}"
        return f"\x1bO{function}"
    return None


def _xterm_modifier(modifiers: set[str]) -> int:
    return (
        1
        + (1 if "Shift" in modifiers else 0)
        + (2 if "Alt" in modifiers else 0)
        + (4 if "Ctrl" in modifiers else 0)
    )
