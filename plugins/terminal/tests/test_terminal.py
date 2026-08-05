from __future__ import annotations

import os
import sys
import tempfile
import unittest

from mirador_plugin_sdk import KeyEvent
from mirador_terminal.backend import default_command, spawn_backend
from mirador_terminal.emulator import Emulator
from mirador_terminal.keys import encode_key
from mirador_terminal.plugin import TerminalPlugin


class EmulatorTests(unittest.TestCase):
    def test_styles_and_truecolour_become_host_wire_colours(self):
        emulator = Emulator(6, 2)
        emulator.feed("\x1b[31;1mred\x1b[0m\x1b[38;2;17;34;51mhex")
        spans = emulator.lines()[0].spans
        self.assertEqual(spans[0].fg, "ansi:1")
        self.assertTrue(spans[0].bold)
        self.assertEqual(spans[-1].fg, "#112233")

    def test_cursor_reports_are_returned_even_when_the_sequence_is_split(self):
        emulator = Emulator(20, 4)
        emulator.feed("abc\x1b[6")
        replies = emulator.feed("n")
        self.assertEqual(replies, ["\x1b[1;4R"])

    def test_private_modes_drive_cursor_keys_and_bracketed_paste(self):
        emulator = Emulator()
        emulator.feed("\x1b[?1h\x1b[?2004h")
        self.assertTrue(emulator.application_cursor)
        self.assertTrue(emulator.bracketed_paste)
        emulator.feed("\x1b[?1l\x1b[?2004l")
        self.assertFalse(emulator.application_cursor)
        self.assertFalse(emulator.bracketed_paste)


class KeyTests(unittest.TestCase):
    def event(self, code, text=None, *modifiers):
        key = "+".join((*modifiers, text or code.title()))
        return KeyEvent(key, code, text, tuple(modifiers))

    def test_printable_control_and_alt_keys(self):
        self.assertEqual(encode_key(self.event("char", "x")), "x")
        self.assertEqual(encode_key(self.event("char", "c", "Ctrl")), "\x03")
        self.assertEqual(encode_key(self.event("char", "x", "Alt")), "\x1bx")

    def test_navigation_respects_application_and_modified_modes(self):
        up = self.event("up")
        self.assertEqual(encode_key(up), "\x1b[A")
        self.assertEqual(encode_key(up, application_cursor=True), "\x1bOA")
        self.assertEqual(encode_key(self.event("left", None, "Ctrl")), "\x1b[1;5D")
        self.assertEqual(encode_key(self.event("pageup", None, "Shift")), "\x1b[5;2~")

    def test_platform_default_is_always_an_argv(self):
        command = default_command()
        self.assertIsInstance(command, list)
        self.assertEqual(len(command), 1)
        self.assertTrue(command[0])
        if os.name == "nt":
            self.assertTrue(command[0].lower().endswith(("cmd.exe", "cmd")))


class BackendTests(unittest.TestCase):
    def test_platform_pty_runs_a_real_child(self):
        with tempfile.TemporaryDirectory() as directory:
            backend = spawn_backend(
                [sys.executable, "-c", "print('MIRADOR_PTY_OK', flush=True)"],
                directory,
                80,
                24,
            )
            output = ""
            try:
                while "MIRADOR_PTY_OK" not in output:
                    output += backend.read(4096)
            except EOFError:
                pass
            finally:
                backend.close()
        self.assertIn("MIRADOR_PTY_OK", output)


class PluginInputTests(unittest.TestCase):
    class FakeBackend:
        def __init__(self):
            self.writes = []

        def write(self, text):
            self.writes.append(text)
            return len(text)

    def test_enter_engages_and_ctrl_g_releases_without_reaching_the_child(self):
        plugin = TerminalPlugin()
        backend = self.FakeBackend()
        plugin._backend = backend

        plugin.on_key(KeyEvent("Enter", "enter", None, ()))
        self.assertTrue(plugin._snapshot().input.capture)
        plugin.on_key(KeyEvent("Ctrl+g", "char", "g", ("Ctrl",)))
        self.assertFalse(plugin._snapshot().input.capture)
        self.assertEqual(backend.writes, [])

    def test_declared_interrupt_key_and_bracketed_paste_reach_the_pty(self):
        plugin = TerminalPlugin()
        backend = self.FakeBackend()
        plugin._backend = backend
        plugin._emulator.feed("\x1b[?2004h")

        plugin._active = True
        plugin.on_key(KeyEvent("Ctrl+x", "char", "x", ("Ctrl",)))
        plugin.on_paste("one\ntwo")
        self.assertEqual(
            backend.writes,
            ["\x03", "\x1b[200~one\ntwo\x1b[201~"],
        )


if __name__ == "__main__":
    unittest.main()
