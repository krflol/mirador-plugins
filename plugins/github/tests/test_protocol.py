from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from typing import Any


class ProtocolTests(unittest.TestCase):
    def test_module_entrypoint_runs_a_secret_free_protocol_v1_login_session(self):
        with tempfile.TemporaryDirectory() as directory:
            messages = (
                {
                    "type": "hello",
                    "protocol": 1,
                    "config": {
                        "use_gh_auth": False,
                        "state_file": str(Path(directory) / "state.json"),
                    },
                    "cwd": directory,
                },
                {"type": "resize", "columns": 45, "rows": 12},
                {"type": "focus", "focused": True},
                {"type": "paste", "text": "acme/widget"},
                {
                    "type": "key",
                    "key": "Enter",
                    "code": "Enter",
                    "text": None,
                    "modifiers": [],
                },
                {"type": "paste", "text": "protocol-secret-token"},
                {
                    "type": "key",
                    "key": "Ctrl+u",
                    "code": "Char",
                    "text": None,
                    "modifiers": ["Ctrl"],
                },
                {"type": "shutdown"},
            )
            wire = b"".join(
                json.dumps(message, separators=(",", ":")).encode("utf-8") + b"\n"
                for message in messages
            )
            environment = dict(os.environ)
            environment.pop("GH_TOKEN", None)
            environment.pop("GITHUB_TOKEN", None)

            result = subprocess.run(
                [sys.executable, "-m", "mirador_github"],
                input=wire,
                capture_output=True,
                check=False,
                timeout=10,
                env=environment,
            )
            state = json.loads((Path(directory) / "state.json").read_text(encoding="utf-8"))

        self.assertEqual(result.returncode, 0, result.stderr.decode("utf-8", errors="replace"))
        self.assertEqual(result.stderr, b"")
        self.assertNotIn(b"protocol-secret-token", result.stdout)
        self.assertEqual(state["repository"], "acme/widget")
        output: list[dict[str, Any]] = [json.loads(line) for line in result.stdout.splitlines()]
        self.assertEqual(output[0]["type"], "ready")
        self.assertEqual(output[0]["protocol"], 1)
        frames = [message for message in output if message["type"] == "frame"]
        self.assertGreaterEqual(len(frames), 4)
        self.assertEqual([frame["revision"] for frame in frames], list(range(1, len(frames) + 1)))
        self.assertTrue(all(frame["input"]["capture"] for frame in frames))
        self.assertTrue(all(frame["input"]["paste"] for frame in frames))
        self.assertTrue(all("Ctrl+c" not in frame["input"]["keys"] for frame in frames))


if __name__ == "__main__":
    unittest.main()
