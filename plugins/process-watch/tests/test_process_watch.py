from __future__ import annotations

import sys
import tempfile
import time
import unittest
from pathlib import Path

from mirador_plugin_sdk import Frame, KeyEvent
from mirador_process_watch.plugin import (
    MAX_LINE_CHARACTERS,
    ProcessWatchPlugin,
    _clean_line,
    _name,
)


def wait_for(predicate, *, timeout=10):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return
        time.sleep(0.02)
    raise AssertionError("condition did not become true before timeout")


class Harness(ProcessWatchPlugin):
    def __init__(self):
        super().__init__()
        self.frames: list[Frame] = []
        self.watched: list[str] = []

    def publish(self, frame):
        self.frames.append(frame)

    def watch(self, text):
        self.watched.append(text)


class ProcessWatchTests(unittest.TestCase):
    def start(self, script, **config):
        plugin = Harness()
        values = {
            "name": "Test command",
            "command": [sys.executable, "-u", "-c", script],
            "autostart": True,
            **config,
        }
        plugin.on_start(values, tempfile.gettempdir())
        self.addCleanup(plugin.on_shutdown)
        return plugin

    def test_a_real_process_reports_output_exit_and_watch_event(self):
        plugin = self.start("print('PROCESS_WATCH_OK', flush=True)")
        wait_for(lambda: plugin._phase == "finished")

        self.assertEqual(plugin._exit_code, 0)
        self.assertIn("PROCESS_WATCH_OK", plugin._lines)
        self.assertEqual(len(plugin.watched), 1)
        self.assertIn("finished successfully", plugin.watched[0])
        snapshot = plugin._snapshot()
        self.assertIn("r", snapshot.input.keys)
        self.assertFalse(snapshot.input.capture)
        self.assertFalse(snapshot.input.interrupt)

    def test_nonzero_exit_is_visible_and_notified(self):
        plugin = self.start("import sys; print('bad', flush=True); raise SystemExit(7)")
        wait_for(lambda: plugin._phase == "finished")

        self.assertEqual(plugin._exit_code, 7)
        self.assertIn("status 7", plugin.watched[0])
        self.assertIn("Exited 7", plugin._snapshot().lines[0].spans[0].text)

    def test_output_is_plain_and_bounded(self):
        plugin = self.start(
            "[print(f'line {index}', flush=True) for index in range(30)]",
            output_lines=10,
        )
        wait_for(lambda: plugin._phase == "finished")

        self.assertEqual(len(plugin._lines), 10)
        self.assertEqual(plugin._lines[0], "line 20")
        self.assertEqual(plugin._lines[-1], "line 29")
        self.assertEqual(_clean_line("\x1b[31mred\x1b[0m\r\n"), "red")

    def test_one_unterminated_output_line_cannot_grow_without_bound(self):
        plugin = self.start(
            "import sys; sys.stdout.write('x' * 50000); sys.stdout.flush()",
            output_lines=10,
        )
        wait_for(lambda: plugin._phase == "finished")

        self.assertEqual(len(plugin._lines), 10)
        self.assertTrue(all(len(line) <= MAX_LINE_CHARACTERS for line in plugin._lines))

    def test_x_stops_the_process_without_claiming_ctrl_c_or_notifying(self):
        with tempfile.TemporaryDirectory() as directory:
            marker = Path(directory) / "orphaned-child.txt"
            child = (
                "import os,pathlib,signal,time; "
                "signal.signal(signal.SIGTERM, signal.SIG_IGN) if os.name != 'nt' else None; "
                "time.sleep(2); "
                f"pathlib.Path({str(marker)!r}).write_text('orphaned')"
            )
            parent = (
                "import subprocess,sys,time; "
                f"subprocess.Popen([sys.executable, '-c', {child!r}]); "
                "print('started', flush=True); time.sleep(30)"
            )
            plugin = self.start(parent)
            wait_for(lambda: plugin._phase == "running" and bool(plugin._lines))
            self.assertNotIn("Ctrl+c", plugin._snapshot().input.keys)

            plugin.on_key(KeyEvent("x", "char", "x", ()))
            wait_for(lambda: plugin._phase == "stopped")
            time.sleep(2.25)

            self.assertIsNone(plugin._process)
            self.assertEqual(plugin.watched, [])
            self.assertFalse(marker.exists(), "stopping must include descendants")

    def test_missing_executable_becomes_a_retryable_failed_state(self):
        plugin = Harness()
        plugin.on_start(
            {
                "name": "Missing",
                "command": ["mirador-command-that-cannot-exist-4f7244"],
                "autostart": True,
            },
            tempfile.gettempdir(),
        )
        self.addCleanup(plugin.on_shutdown)
        wait_for(lambda: plugin._phase == "failed")

        self.assertIn("could not start", plugin._error)
        self.assertIn("r", plugin._snapshot().input.keys)
        self.assertEqual(len(plugin.watched), 1)

    def test_name_must_be_one_plain_line(self):
        with self.assertRaisesRegex(ValueError, "plain-text line"):
            _name("not\none line", "ignored")


if __name__ == "__main__":
    unittest.main()
