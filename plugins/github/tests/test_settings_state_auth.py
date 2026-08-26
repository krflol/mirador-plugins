from __future__ import annotations

import json
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from mirador_github.auth import AuthError, token_from_gh
from mirador_github.models import Check, CheckSummary, PullRequest
from mirador_github.settings import Settings
from mirador_github.state import (
    MAX_STATE_BYTES,
    MAX_WATCH_EVENTS,
    Outcome,
    SavedState,
    StateStore,
    completed_transitions,
    next_state,
)


def pull_request(
    number: int,
    *,
    head: str = "head-1",
    checks: str = "pending",
    review: str = "review_required",
) -> PullRequest:
    check_values = {
        "pending": (Check("ci", "running"),),
        "failure": (Check("ci", "failed"),),
        "success": (Check("ci", "passed"),),
        "none": (),
    }[checks]
    return PullRequest(
        number=number,
        title="Change",
        url=f"https://github.com/acme/widget/pull/{number}",
        author="octocat",
        is_draft=False,
        head_sha=head,
        head_ref="feature",
        base_ref="main",
        updated_at="",
        review=review,
        checks=CheckSummary(check_values),
    )


class SettingsTests(unittest.TestCase):
    def test_repository_is_optional_and_uses_a_generic_state_file(self):
        settings = Settings.from_config({}, "")

        self.assertIsNone(settings.repository)
        self.assertIsNone(settings.owner)
        self.assertIsNone(settings.name)
        self.assertEqual(settings.state_file.name, "github.json")

    def test_configuration_is_strict_typed_and_cross_platform(self):
        with tempfile.TemporaryDirectory() as directory:
            settings = Settings.from_config(
                {
                    "repository": "acme/widget",
                    "refresh_seconds": 90,
                    "max_pull_requests": 12,
                    "timeout_seconds": 8,
                    "token_env": "MY_GITHUB_TOKEN",
                    "use_gh_auth": False,
                    "gh_command": ["custom-gh"],
                    "state_file": "github.json",
                    "watch_checks": False,
                    "watch_reviews": True,
                },
                directory,
            )

            self.assertEqual((settings.owner, settings.name), ("acme", "widget"))
            self.assertEqual(settings.state_file, (Path(directory) / "github.json").resolve())
            self.assertEqual(settings.token({"MY_GITHUB_TOKEN": " chosen "}), "chosen")
            self.assertEqual(settings.token({"GH_TOKEN": "fallback"}), "fallback")

    def test_credentials_unknown_keys_and_invalid_ranges_are_rejected(self):
        with self.assertRaisesRegex(ValueError, "cannot be stored"):
            Settings.from_config({"repository": "a/b", "token": "secret"}, "")
        with self.assertRaisesRegex(ValueError, "unknown"):
            Settings.from_config({"repository": "a/b", "branch": "main"}, "")
        with self.assertRaisesRegex(ValueError, "owner/name"):
            Settings.from_config({"repository": "not a repository"}, "")
        with self.assertRaisesRegex(ValueError, "owner/name"):
            Settings.from_config({"repository": "bad-/repository"}, "")
        with self.assertRaisesRegex(ValueError, "30 through 3600"):
            Settings.from_config({"repository": "a/b", "refresh_seconds": 2}, "")


class StateTests(unittest.TestCase):
    def test_only_completed_transitions_emit_watch_messages(self):
        initial = (pull_request(81), pull_request(84, checks="failure", review="none"))
        baseline = next_state("acme/widget", initial)

        progress = completed_transitions(
            "widget",
            baseline,
            (pull_request(81, checks="failure"), pull_request(84, checks="pending", review="none")),
            watch_checks=True,
            watch_reviews=True,
        )
        completed = completed_transitions(
            "widget",
            baseline,
            (
                pull_request(81, checks="success", review="approved"),
                pull_request(84, checks="success", review="none"),
            ),
            watch_checks=True,
            watch_reviews=True,
        )

        self.assertEqual(progress, ())
        self.assertEqual(
            completed,
            (
                "widget #81: CI passed",
                "widget #81: review approved",
                "widget #84: CI passed",
            ),
        )

    def test_initial_snapshot_and_new_pull_request_do_not_create_false_outcomes(self):
        current = (pull_request(1, checks="success", review="approved"),)
        self.assertEqual(
            completed_transitions(
                "widget",
                SavedState(repository="acme/widget"),
                current,
                watch_checks=True,
                watch_reviews=True,
            ),
            (),
        )
        self.assertEqual(
            completed_transitions(
                "widget",
                SavedState("acme/widget", True, ()),
                current,
                watch_checks=True,
                watch_reviews=True,
            ),
            (),
        )

    def test_a_new_head_that_is_already_green_is_a_new_completed_outcome(self):
        previous = SavedState(
            "acme/widget",
            True,
            (Outcome(7, "old", "success", "approved"),),
        )
        messages = completed_transitions(
            "widget",
            previous,
            (pull_request(7, head="new", checks="success", review="approved"),),
            watch_checks=True,
            watch_reviews=True,
        )
        self.assertEqual(messages, ("widget #7: CI passed",))

    def test_watch_event_batch_is_strictly_bounded(self):
        old = tuple(pull_request(number) for number in range(1, 21))
        current = tuple(
            pull_request(number, checks="success", review="approved") for number in range(1, 21)
        )

        messages = completed_transitions(
            "widget",
            next_state("acme/widget", old),
            current,
            watch_checks=True,
            watch_reviews=True,
        )

        self.assertEqual(len(messages), MAX_WATCH_EVENTS)

    def test_state_round_trips_atomically_and_wrong_or_corrupt_state_is_ignored(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "github.json"
            store = StateStore(path)
            state = next_state("acme/widget", (pull_request(4, checks="success"),))
            store.save(state)
            self.assertEqual(store.load("acme/widget"), state)
            self.assertEqual(store.load(), state)
            self.assertFalse(store.load("other/repo").initialized)

            path.write_text("not json", encoding="utf-8")
            self.assertFalse(store.load("acme/widget").initialized)
            path.write_text(json.dumps({"version": 99}), encoding="utf-8")
            self.assertFalse(store.load("acme/widget").initialized)
            path.write_bytes(b"{" + b"x" * MAX_STATE_BYTES + b"}")
            self.assertFalse(store.load("acme/widget").initialized)


class AuthTests(unittest.TestCase):
    def test_gh_auth_token_is_consumed_without_shell_or_stderr(self):
        completed = subprocess.CompletedProcess(
            ["gh", "auth", "token", "--hostname", "github.com"],
            0,
            stdout=b"gh-secret\n",
            stderr=b"must not surface",
        )
        with patch("subprocess.run", return_value=completed) as run:
            token = token_from_gh(("gh",), 4)

        self.assertEqual(token, "gh-secret")
        self.assertEqual(
            run.call_args.args[0],
            ["gh", "auth", "token", "--hostname", "github.com"],
        )
        self.assertIs(run.call_args.kwargs["stdout"], subprocess.PIPE)
        self.assertIs(run.call_args.kwargs["stderr"], subprocess.DEVNULL)
        self.assertNotIn("shell", run.call_args.kwargs)

    def test_missing_failed_timed_out_and_oversized_gh_results_are_safe(self):
        with patch("subprocess.run", side_effect=FileNotFoundError):
            with self.assertRaisesRegex(AuthError, "not found"):
                token_from_gh(("gh",), 2)
        with patch(
            "subprocess.run",
            return_value=subprocess.CompletedProcess([], 1, stdout=b"", stderr=b"secret"),
        ):
            with self.assertRaisesRegex(AuthError, "not signed in") as caught:
                token_from_gh(("gh",), 2)
            self.assertNotIn("secret", str(caught.exception))
        with patch("subprocess.run", side_effect=subprocess.TimeoutExpired(["gh"], 2)):
            with self.assertRaisesRegex(AuthError, "timed out"):
                token_from_gh(("gh",), 2)
        with patch(
            "subprocess.run",
            return_value=subprocess.CompletedProcess([], 0, stdout=b"x" * 5_000, stderr=b""),
        ):
            with self.assertRaisesRegex(AuthError, "invalid"):
                token_from_gh(("gh",), 2)


if __name__ == "__main__":
    unittest.main()
