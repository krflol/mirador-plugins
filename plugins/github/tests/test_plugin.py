from __future__ import annotations

import tempfile
import threading
import time
import unittest
from pathlib import Path

from mirador_github.api import ApiError
from mirador_github.auth import AuthError
from mirador_github.models import Check, CheckSummary, PullRequest, RepositorySnapshot
from mirador_github.plugin import GitHubPlugin
from mirador_github.state import SavedState, StateStore
from mirador_plugin_sdk import Frame, KeyEvent


def key(name: str, *, text: str | None = None) -> KeyEvent:
    return KeyEvent(
        name, "char", text if text is not None else name if len(name) == 1 else None, ()
    )


def pull_request(
    number: int,
    *,
    title: str = "Improve the widget",
    head: str = "head-1",
    checks: str = "pending",
    review: str = "review_required",
    draft: bool = False,
) -> PullRequest:
    values = {
        "pending": (Check("linux", "passed"), Check("windows", "running")),
        "failure": (Check("linux", "passed"), Check("windows", "failed")),
        "success": (Check("linux", "passed"), Check("windows", "passed")),
        "none": (),
    }[checks]
    return PullRequest(
        number=number,
        title=title,
        url=f"https://github.com/acme/widget/pull/{number}",
        author="octocat",
        is_draft=draft,
        head_sha=head,
        head_ref=f"feature-{number}",
        base_ref="main",
        updated_at="2026-08-26T12:00:00Z",
        review=review,
        checks=CheckSummary(values),
    )


def snapshot(*pull_requests: PullRequest) -> RepositorySnapshot:
    return RepositorySnapshot(
        "acme/widget",
        "https://github.com/acme/widget",
        tuple(pull_requests),
    )


class FakeApi:
    def __init__(self, value: RepositorySnapshot | Exception) -> None:
        self.value = value
        self.calls = 0
        self.tokens: list[str] = []
        self.repositories: list[tuple[str, str, int]] = []
        self._lock = threading.Lock()

    def pull_requests(self, token, owner, name, *, limit=20):
        with self._lock:
            self.calls += 1
            self.tokens.append(token)
            self.repositories.append((owner, name, limit))
            value = self.value
        if isinstance(value, Exception):
            raise value
        return value


class BlockingApi(FakeApi):
    def __init__(self, value: RepositorySnapshot) -> None:
        super().__init__(value)
        self.block = False
        self.started = threading.Event()
        self.release = threading.Event()

    def pull_requests(self, token, owner, name, *, limit=20):
        if self.block:
            self.started.set()
            if not self.release.wait(2):
                raise TimeoutError("test did not release the GitHub request")
        return super().pull_requests(token, owner, name, limit=limit)


class Harness(GitHubPlugin):
    def __init__(self, api: FakeApi, **values) -> None:
        super().__init__(api_factory=lambda _timeout: api, **values)
        self.frames: list[Frame] = []
        self.watched: list[str] = []
        self.logged: list[str] = []
        self._test_lock = threading.Lock()

    def publish(self, frame: Frame) -> None:
        with self._test_lock:
            self.frames.append(frame)

    def watch(self, text: str) -> None:
        with self._test_lock:
            self.watched.append(text)

    def log(self, message: object) -> None:
        with self._test_lock:
            self.logged.append(str(message))

    def latest(self) -> Frame:
        with self._test_lock:
            return self.frames[-1]


def wait_for(condition, message: str = "condition") -> None:
    deadline = time.monotonic() + 3.0
    while time.monotonic() < deadline:
        if condition():
            return
        time.sleep(0.01)
    raise AssertionError(f"timed out waiting for {message}")


class PluginTests(unittest.TestCase):
    def start(
        self,
        directory: str,
        api: FakeApi,
        *,
        environment=None,
        **values,
    ) -> tuple[Harness, Path]:
        state = Path(directory) / "github.json"
        plugin = Harness(api, environment=environment or {}, **values)
        plugin.on_start(
            {
                "repository": "acme/widget",
                "state_file": str(state),
                "use_gh_auth": False,
            },
            directory,
        )
        self.addCleanup(plugin.on_shutdown)
        return plugin, state

    def test_ready_panel_matches_the_pr_checks_review_and_detail_contract(self):
        current = snapshot(
            pull_request(84, checks="success", review="approved"),
            pull_request(
                81,
                title="Fix tagged-PDF structure tree",
                checks="failure",
                review="changes_requested",
            ),
            pull_request(77, draft=True, checks="pending", review="none"),
        )
        api = FakeApi(current)
        opened: list[str] = []
        with tempfile.TemporaryDirectory() as directory:
            plugin, _ = self.start(
                directory,
                api,
                environment={"GITHUB_TOKEN": "secret"},
                url_opener=lambda url: not opened.append(url),
            )
            wait_for(lambda: plugin.latest().counter == "3 open", "initial GitHub snapshot")

            frame = plugin.latest()
            rendered = "\n".join(span.text for line in frame.lines for span in line.spans)
            self.assertEqual(frame.title, "GitHub · acme/widget")
            self.assertIn("✓ 2/2", rendered)
            self.assertIn("changes requested", rendered)
            self.assertIn("#84 Improve the widget", rendered)
            self.assertFalse(frame.input.capture)
            self.assertTrue({"j", "k", "Enter", "r", "o"}.issubset(frame.input.keys))
            self.assertNotIn("c", frame.input.keys)
            reserved = {
                "q",
                "Tab",
                "BackTab",
                "?",
                "w",
                "m",
                "t",
                "Ctrl+c",
                "Ctrl+Up",
                "Ctrl+Down",
                "Ctrl+Left",
                "Ctrl+Right",
                *(str(number) for number in range(1, 10)),
            }
            self.assertTrue(reserved.isdisjoint(frame.input.keys))
            self.assertEqual(plugin.watched, [])

            plugin.on_key(key("j"))
            plugin.on_key(key("Enter"))
            detail = "\n".join(span.text for line in plugin.latest().lines for span in line.spans)
            self.assertIn("#81 Fix tagged-PDF structure tree", detail)
            self.assertIn("CHECKS · 1 failed · 1 passed", detail)
            plugin.on_key(key("o"))
            wait_for(lambda: bool(opened), "browser open")
            self.assertEqual(opened, ["https://github.com/acme/widget/pull/81"])

    def test_unconfigured_panel_asks_remembers_and_can_change_repository(self):
        api = FakeApi(snapshot(pull_request(1, checks="success", review="approved")))
        with tempfile.TemporaryDirectory() as directory:
            state = Path(directory) / "github.json"
            plugin = Harness(api, environment={})
            plugin.on_start(
                {
                    "state_file": str(state),
                    "use_gh_auth": False,
                },
                directory,
            )
            self.addCleanup(plugin.on_shutdown)

            setup = plugin.latest()
            self.assertEqual(setup.title, "GitHub")
            self.assertEqual(setup.counter, "setup")
            self.assertTrue(setup.input.capture)
            self.assertTrue(setup.input.paste)
            self.assertEqual(api.calls, 0)

            plugin.on_key(key("Enter"))
            self.assertIn(
                "owner/name",
                "".join(span.text for line in plugin.latest().lines for span in line.spans),
            )
            plugin.on_paste("acme/widget\n")
            plugin.on_key(key("Enter"))

            login = plugin.latest()
            self.assertEqual(login.counter, "login")
            self.assertEqual(login.title, "GitHub · acme/widget")
            self.assertIn("Ctrl+R", {binding.key for binding in login.bindings})
            self.assertEqual(api.calls, 0)
            self.assertEqual(StateStore(state).load().repository, "acme/widget")

            plugin.on_paste("secret")
            plugin.on_key(key("Enter"))
            wait_for(lambda: plugin.latest().counter == "1 open", "selected repository")
            self.assertEqual(api.repositories, [("acme", "widget", 20)])
            self.assertIn("c", plugin.latest().input.keys)

            plugin.on_key(key("c"))
            self.assertEqual(plugin.latest().counter, "setup")
            plugin._last_attempt = 0.0
            plugin.on_tick()
            self.assertEqual(plugin.latest().counter, "setup")
            self.assertEqual(api.calls, 1)
            plugin.on_key(key("Ctrl+u"))
            plugin.on_paste("other/project")
            plugin.on_key(key("Enter"))
            wait_for(lambda: api.calls == 2, "changed repository")

            self.assertEqual(api.repositories[-1], ("other", "project", 20))
            self.assertEqual(plugin.latest().title, "GitHub · other/project")
            self.assertEqual(plugin.watched, [])
            saved = StateStore(state).load()
            self.assertEqual(saved.repository, "other/project")
            self.assertTrue(saved.initialized)

    def test_unconfigured_panel_reuses_its_remembered_repository(self):
        api = FakeApi(snapshot())
        with tempfile.TemporaryDirectory() as directory:
            state = Path(directory) / "github.json"
            StateStore(state).save(SavedState(repository="acme/widget"))
            plugin = Harness(api, environment={})
            plugin.on_start(
                {
                    "state_file": str(state),
                    "use_gh_auth": False,
                },
                directory,
            )
            self.addCleanup(plugin.on_shutdown)

            self.assertEqual(plugin.latest().counter, "login")
            self.assertEqual(plugin.latest().title, "GitHub · acme/widget")
            self.assertEqual(api.calls, 0)

    def test_refresh_watches_only_ci_passed_and_review_approved(self):
        api = FakeApi(snapshot(pull_request(81), pull_request(84, checks="failure", review="none")))
        with tempfile.TemporaryDirectory() as directory:
            plugin, _ = self.start(directory, api, environment={"GH_TOKEN": "secret"})
            wait_for(lambda: api.calls == 1 and plugin.latest().counter == "2 open", "baseline")
            self.assertEqual(plugin.watched, [])

            api.value = snapshot(
                pull_request(81, checks="success", review="approved"),
                pull_request(84, checks="pending", review="none"),
            )
            plugin.on_key(key("r"))
            wait_for(lambda: api.calls >= 2 and len(plugin.watched) == 2, "completed outcomes")
            self.assertEqual(
                plugin.watched,
                ["widget #81: CI passed", "widget #81: review approved"],
            )

            api.value = snapshot(
                pull_request(81, checks="success", review="approved"),
                pull_request(84, checks="success", review="none"),
            )
            plugin.on_key(key("r"))
            wait_for(lambda: api.calls >= 3 and len(plugin.watched) == 3, "second completion")
            self.assertEqual(plugin.watched[-1], "widget #84: CI passed")

            plugin.on_key(key("r"))
            wait_for(
                lambda: (
                    api.calls >= 4
                    and plugin.latest().counter == "2 open"
                    and "refresh" not in plugin._job_tags
                ),
                "unchanged refresh",
            )
            self.assertEqual(len(plugin.watched), 3)

    def test_masked_in_panel_token_is_ephemeral_and_never_enters_state_or_frames(self):
        api = FakeApi(snapshot(pull_request(1, checks="success")))
        with tempfile.TemporaryDirectory() as directory:
            plugin, state = self.start(directory, api, environment={})
            frame = plugin.latest()
            self.assertEqual(frame.counter, "login")
            self.assertTrue(frame.input.capture)
            self.assertTrue(frame.input.paste)

            plugin.on_paste("ghp_super-secret\n")
            login_text = "".join(span.text for line in plugin.latest().lines for span in line.spans)
            self.assertNotIn("ghp_super-secret", login_text)
            self.assertIn("•", login_text)
            plugin.on_key(key("Enter"))
            wait_for(lambda: plugin.latest().counter == "1 open", "token authentication")

            self.assertEqual(api.tokens, ["ghp_super-secret"])
            self.assertEqual(plugin._token_entry, "")
            self.assertNotIn("ghp_super-secret", state.read_text(encoding="utf-8"))
            plugin.on_shutdown()
            self.assertIsNone(plugin._token)

    def test_gh_auth_is_an_optional_background_fallback(self):
        api = FakeApi(snapshot())
        calls = []
        now = [100.0]

        def gh_token(command, timeout):
            calls.append((tuple(command), timeout))
            return "from-gh"

        with tempfile.TemporaryDirectory() as directory:
            plugin = Harness(
                api,
                environment={},
                gh_token_provider=gh_token,
                clock=lambda: now[0],
            )
            plugin.on_start(
                {
                    "repository": "acme/widget",
                    "state_file": str(Path(directory) / "state.json"),
                    "gh_command": ["gh-custom"],
                },
                directory,
            )
            self.addCleanup(plugin.on_shutdown)
            wait_for(lambda: plugin.latest().counter.startswith("0 open"), "gh authentication")

            self.assertEqual(calls, [(("gh-custom",), 15.0)])
            self.assertEqual(api.tokens, ["from-gh"])

            plugin.on_tick()
            time.sleep(0.05)
            self.assertEqual(api.calls, 1)
            now[0] = 161.0
            plugin.on_tick()
            wait_for(lambda: api.calls == 2, "scheduled refresh after GitHub CLI auth")

    def test_failed_gh_auth_and_rejected_api_token_return_to_login(self):
        with tempfile.TemporaryDirectory() as directory:
            api = FakeApi(snapshot())

            def no_gh(_command, _timeout):
                raise AuthError("not signed in; paste a token below")

            plugin = Harness(api, environment={}, gh_token_provider=no_gh)
            plugin.on_start(
                {
                    "repository": "acme/widget",
                    "state_file": str(Path(directory) / "one.json"),
                },
                directory,
            )
            self.addCleanup(plugin.on_shutdown)
            wait_for(lambda: plugin.latest().counter == "login", "gh fallback login")
            self.assertTrue(plugin.latest().input.capture)
            self.assertIn("not signed in", str(plugin.latest().lines[-1].spans[0].text))

            rejected = FakeApi(ApiError("GitHub rejected the token", status=401))
            other, _ = self.start(directory, rejected, environment={"GITHUB_TOKEN": "bad"})
            wait_for(lambda: other.latest().counter == "login", "rejected token login")
            self.assertIsNone(other._token)

            denied = FakeApi(ApiError("GitHub denied the request", status=403))
            third, _ = self.start(directory, denied, environment={"GITHUB_TOKEN": "limited"})
            wait_for(lambda: third.latest().counter == "error", "permission error panel")
            rendered = "\n".join(span.text for line in third.latest().lines for span in line.spans)
            self.assertIn("GitHub denied", rendered)
            self.assertNotIn("No open pull requests", rendered)
            self.assertTrue({"r", "a"}.issubset(third.latest().input.keys))

    def test_compact_frames_remain_bounded_and_every_passive_key_acknowledges(self):
        api = FakeApi(snapshot(pull_request(2), pull_request(1)))
        with tempfile.TemporaryDirectory() as directory:
            plugin, _ = self.start(directory, api, environment={"GITHUB_TOKEN": "secret"})
            wait_for(lambda: plugin.latest().counter == "2 open", "initial snapshot")
            plugin.on_resize(45, 8)
            before = len(plugin.frames)
            plugin.on_key(key("k"))

            frame = plugin.latest()
            self.assertEqual(len(plugin.frames), before + 1)
            self.assertLessEqual(len(frame.lines), 8)
            self.assertTrue(
                all(sum(len(span.text) for span in line.spans) <= 45 for line in frame.lines)
            )

    def test_refresh_preserves_a_selection_changed_while_github_is_responding(self):
        api = BlockingApi(snapshot(pull_request(84), pull_request(81), pull_request(77)))
        with tempfile.TemporaryDirectory() as directory:
            plugin, _ = self.start(directory, api, environment={"GITHUB_TOKEN": "secret"})
            wait_for(lambda: plugin.latest().counter == "3 open", "initial snapshot")

            api.value = snapshot(pull_request(77), pull_request(84), pull_request(81))
            api.block = True
            plugin.on_key(key("r"))
            try:
                self.assertTrue(api.started.wait(1), "refresh did not reach the API")
                plugin.on_key(key("j"))
                self.assertEqual(plugin._selected_pull_request_number(), 81)
            finally:
                api.release.set()

            wait_for(
                lambda: api.calls == 2 and plugin.latest().counter == "3 open",
                "reordered refresh",
            )
            self.assertEqual(plugin._selected_pull_request_number(), 81)

    def test_invalid_configuration_does_not_make_shutdown_raise_again(self):
        plugin = Harness(FakeApi(snapshot()), environment={})
        with self.assertRaisesRegex(ValueError, "owner/name"):
            plugin.on_start({"repository": "invalid"}, "")
        plugin.on_shutdown()


if __name__ == "__main__":
    unittest.main()
