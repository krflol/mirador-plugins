"""Optional Python surface for Mirador's language-neutral plugin protocol."""

from .model import Binding, Cursor, Frame, InputPolicy, KeyEvent, Line, MouseEvent, Span
from .runtime import (
    FIRST_SUPPORTED_MIRADOR_VERSION,
    MAX_MESSAGE_BYTES,
    PROTOCOL_VERSION,
    Plugin,
    ProtocolError,
    Runtime,
    run,
)

__all__ = [
    "Binding",
    "Cursor",
    "FIRST_SUPPORTED_MIRADOR_VERSION",
    "Frame",
    "InputPolicy",
    "KeyEvent",
    "Line",
    "MAX_MESSAGE_BYTES",
    "MouseEvent",
    "PROTOCOL_VERSION",
    "Plugin",
    "ProtocolError",
    "Runtime",
    "Span",
    "run",
]
