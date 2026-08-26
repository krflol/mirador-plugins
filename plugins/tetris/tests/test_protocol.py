from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from typing import Any


class ProtocolTests(unittest.TestCase):
    def test_module_entrypoint_completes_a_protocol_v1_session(self):
        with tempfile.TemporaryDirectory() as directory:
            messages = (
                {
                    "type": "hello",
                    "protocol": 1,
                    "config": {"seed": 7, "state_file": str(Path(directory) / "state.json")},
                    "cwd": directory,
                },
                {"type": "resize", "columns": 28, "rows": 15},
                {"type": "focus", "focused": True},
                {"type": "key", "key": "Left", "code": "Left", "text": None, "modifiers": []},
                {"type": "tick"},
                {"type": "shutdown"},
            )
            wire = b"".join(
                json.dumps(message, separators=(",", ":")).encode("utf-8") + b"\n"
                for message in messages
            )

            result = subprocess.run(
                [sys.executable, "-m", "mirador_tetris"],
                input=wire,
                capture_output=True,
                check=False,
                timeout=10,
            )

        self.assertEqual(result.returncode, 0, result.stderr.decode("utf-8", errors="replace"))
        self.assertEqual(result.stderr, b"")
        output: list[dict[str, Any]] = [json.loads(line) for line in result.stdout.splitlines()]
        self.assertEqual(output[0]["type"], "ready")
        self.assertEqual(output[0]["protocol"], 1)
        frames = [message for message in output if message["type"] == "frame"]
        self.assertGreaterEqual(len(frames), 4)
        self.assertEqual([frame["revision"] for frame in frames], list(range(1, len(frames) + 1)))
        self.assertTrue(all(frame["input"]["capture"] is False for frame in frames))
        self.assertTrue(all("Ctrl+c" not in frame["input"]["keys"] for frame in frames))
        self.assertTrue(
            all(
                sum(len(span["text"]) for span in line["spans"]) <= 28
                for frame in frames[1:]
                for line in frame["lines"]
            )
        )


if __name__ == "__main__":
    unittest.main()
