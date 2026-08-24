from __future__ import annotations

import io
import json
import threading
import unittest

from mirador_plugin_sdk import (
    FIRST_SUPPORTED_MIRADOR_VERSION,
    PROTOCOL_VERSION,
    Frame,
    KeyEvent,
    Line,
    Plugin,
    run,
)


def wire(*messages: dict) -> io.BytesIO:
    return io.BytesIO(b"".join(json.dumps(message).encode("utf-8") + b"\n" for message in messages))


def messages(stream: io.BytesIO) -> list[dict]:
    return [json.loads(line) for line in stream.getvalue().splitlines()]


class Recorder(Plugin):
    title = "Recorder"
    refresh_ms = 20

    def __init__(self) -> None:
        super().__init__()
        self.started = None
        self.keys: list[KeyEvent] = []
        self.closed = False

    def on_start(self, config, cwd):
        self.started = (config, cwd)
        self.watch("recorder started")
        self.publish(Frame(lines=(Line.text("ready", fg="theme:success"),)))

    def on_key(self, event):
        self.keys.append(event)

    def on_shutdown(self):
        self.closed = True


class RuntimeTests(unittest.TestCase):
    def test_callbacks_receive_typed_events_and_ready_precedes_frames(self):
        plugin = Recorder()
        output = io.BytesIO()
        code = run(
            plugin,
            stdin=wire(
                {
                    "type": "hello",
                    "protocol": PROTOCOL_VERSION,
                    "host_version": FIRST_SUPPORTED_MIRADOR_VERSION,
                    "plugin": "recorder",
                    "config": {"answer": 42},
                    "cwd": "/work",
                },
                {
                    "type": "key",
                    "key": "Ctrl+x",
                    "code": "char",
                    "text": "x",
                    "modifiers": ["Ctrl"],
                },
                {"type": "shutdown"},
            ),
            stdout=output,
            stderr=io.StringIO(),
        )

        self.assertEqual(code, 0)
        self.assertEqual(FIRST_SUPPORTED_MIRADOR_VERSION, "1.6.0")
        self.assertEqual(plugin.started, ({"answer": 42}, "/work"))
        self.assertEqual(plugin.keys[0].key, "Ctrl+x")
        self.assertTrue(plugin.closed)
        sent = messages(output)
        self.assertEqual([item["type"] for item in sent], ["ready", "watch", "frame"])
        self.assertEqual(sent[1]["text"], "recorder started")
        self.assertEqual(sent[2]["revision"], 1)
        self.assertEqual(sent[2]["lines"][0]["spans"][0]["fg"], "theme:success")
        self.assertNotIn("interrupt", sent[2]["input"])

    def test_watch_events_are_single_bounded_lines(self):
        class BadWatch(Plugin):
            def on_start(self, config, cwd):
                self.watch("two\nlines")

        output = io.BytesIO()
        self.assertEqual(
            run(
                BadWatch(),
                stdin=wire(
                    {"type": "hello", "protocol": 1, "config": {}, "cwd": ""},
                    {"type": "shutdown"},
                ),
                stdout=output,
                stderr=io.StringIO(),
            ),
            2,
        )
        sent = messages(output)
        self.assertEqual([message["type"] for message in sent], ["ready", "error"])
        self.assertTrue(sent[-1]["fatal"])

    def test_publish_is_serialized_across_background_threads(self):
        class Concurrent(Plugin):
            def on_start(self, config, cwd):
                threads = [
                    threading.Thread(target=lambda value=i: self.publish(Frame.text([str(value)])))
                    for i in range(20)
                ]
                for thread in threads:
                    thread.start()
                for thread in threads:
                    thread.join()

        output = io.BytesIO()
        self.assertEqual(
            run(
                Concurrent(),
                stdin=wire(
                    {"type": "hello", "protocol": 1, "config": {}, "cwd": ""},
                    {"type": "shutdown"},
                ),
                stdout=output,
                stderr=io.StringIO(),
            ),
            0,
        )
        frames = [item for item in messages(output) if item["type"] == "frame"]
        self.assertEqual(sorted(item["revision"] for item in frames), list(range(1, 21)))

    def test_a_protocol_mismatch_is_reported_without_calling_start(self):
        plugin = Recorder()
        output = io.BytesIO()
        self.assertEqual(
            run(
                plugin,
                stdin=wire({"type": "hello", "protocol": 99, "config": {}, "cwd": ""}),
                stdout=output,
                stderr=io.StringIO(),
            ),
            2,
        )
        self.assertIsNone(plugin.started)
        self.assertEqual(messages(output)[0]["type"], "error")
        self.assertTrue(messages(output)[0]["fatal"])

    def test_an_unterminated_host_message_is_not_an_implicit_json_line(self):
        output = io.BytesIO()
        hello = json.dumps(
            {
                "type": "hello",
                "protocol": PROTOCOL_VERSION,
                "host_version": FIRST_SUPPORTED_MIRADOR_VERSION,
                "plugin": "recorder",
                "config": {},
                "cwd": "",
            }
        ).encode("utf-8")

        self.assertEqual(
            run(Recorder(), stdin=io.BytesIO(hello), stdout=output, stderr=io.StringIO()),
            2,
        )
        sent = messages(output)
        self.assertEqual([message["type"] for message in sent], ["error"])
        self.assertIn("newline-terminated", sent[0]["message"])
        self.assertTrue(sent[0]["fatal"])

    def test_print_cannot_silently_corrupt_the_protocol_stream(self):
        class Noisy(Plugin):
            def on_start(self, config, cwd):
                print("not JSON")

        output = io.BytesIO()
        diagnostics = io.StringIO()
        self.assertEqual(
            run(
                Noisy(),
                stdin=wire(
                    {"type": "hello", "protocol": 1, "config": {}, "cwd": ""},
                    {"type": "shutdown"},
                ),
                stdout=output,
                stderr=diagnostics,
            ),
            1,
        )
        sent = messages(output)
        self.assertEqual([message["type"] for message in sent], ["ready", "error"])
        self.assertTrue(sent[-1]["fatal"])
        self.assertNotIn(b"not JSON", output.getvalue())


if __name__ == "__main__":
    unittest.main()
