from __future__ import annotations

import io
import json
import unittest
import urllib.error
from unittest.mock import patch

from mirador_github.api import (
    MAX_RESPONSE_BYTES,
    ApiError,
    GitHubApi,
    parse_repository_catalog,
    parse_snapshot,
)


def check_run(name: str, status: str = "COMPLETED", conclusion: str | None = "SUCCESS"):
    return {
        "__typename": "CheckRun",
        "name": name,
        "status": status,
        "conclusion": conclusion,
    }


def status_context(name: str, state: str):
    return {
        "__typename": "StatusContext",
        "context": name,
        "state": state,
    }


def pull_request(
    number: int,
    *,
    title: str = "Improve the widget",
    draft: bool = False,
    review: str | None = None,
    checks: list[dict] | None = None,
    head: str = "abc123",
):
    return {
        "number": number,
        "title": title,
        "url": f"https://github.com/acme/widget/pull/{number}",
        "author": {"login": "octocat"},
        "isDraft": draft,
        "headRefOid": head,
        "headRefName": "feature",
        "baseRefName": "main",
        "updatedAt": "2026-08-26T12:00:00Z",
        "reviewDecision": review,
        "statusCheckRollup": {
            "contexts": {"nodes": checks or []},
        },
    }


def response(*pull_requests: dict, total_count: int | None = None):
    return {
        "data": {
            "repository": {
                "nameWithOwner": "acme/widget",
                "url": "https://github.com/acme/widget",
                "pullRequests": {
                    "totalCount": len(pull_requests) if total_count is None else total_count,
                    "nodes": list(pull_requests),
                },
            }
        }
    }


def repository_response(*repositories: dict, total_count: int | None = None):
    return {
        "data": {
            "viewer": {
                "repositories": {
                    "totalCount": len(repositories) if total_count is None else total_count,
                    "nodes": list(repositories),
                }
            }
        }
    }


class Response:
    def __init__(self, value: object, *, declared: int | None = None) -> None:
        self.encoded = json.dumps(value).encode("utf-8")
        self.headers = {"Content-Length": str(declared or len(self.encoded))}

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def read(self, limit: int) -> bytes:
        return self.encoded[:limit]


class ApiTests(unittest.TestCase):
    def test_repository_catalog_is_bounded_typed_and_deduplicated(self):
        catalog = parse_repository_catalog(
            repository_response(
                {
                    "nameWithOwner": "acme/widget",
                    "isPrivate": True,
                    "isArchived": False,
                    "updatedAt": "2026-08-26T12:00:00Z",
                },
                {"nameWithOwner": "ACME/widget"},
                {"nameWithOwner": "invalid"},
                {"nameWithOwner": "other/project", "isArchived": True},
                total_count=84,
            )
        )

        self.assertEqual(catalog.total_count, 84)
        self.assertEqual(
            [repository.name_with_owner for repository in catalog.repositories],
            ["acme/widget", "other/project"],
        )
        self.assertTrue(catalog.repositories[0].is_private)
        self.assertTrue(catalog.repositories[1].is_archived)

        bounded = parse_repository_catalog(
            repository_response(
                *({"nameWithOwner": f"owner/repository-{index}"} for index in range(150)),
                total_count=150,
            ),
            limit=1_000,
        )
        self.assertEqual(len(bounded.repositories), 100)
        self.assertEqual(bounded.total_count, 150)

    def test_client_requests_recent_accessible_repositories(self):
        captured = []

        def open_request(request, timeout):
            captured.append((request, timeout))
            return Response(
                repository_response(
                    {
                        "nameWithOwner": "acme/widget",
                        "isPrivate": False,
                        "isArchived": False,
                        "updatedAt": "2026-08-26T12:00:00Z",
                    }
                )
            )

        with patch("urllib.request.urlopen", side_effect=open_request):
            catalog = GitHubApi(timeout=7).repositories("secret-token", limit=25)

        self.assertEqual(catalog.repositories[0].name_with_owner, "acme/widget")
        request, timeout = captured[0]
        self.assertEqual(timeout, 7)
        payload = json.loads(request.data)
        self.assertEqual(payload["variables"], {"limit": 25})
        self.assertIn("viewer", payload["query"])
        self.assertIn("UPDATED_AT", payload["query"])

    def test_graphql_rollup_maps_checks_reviews_and_drafts(self):
        passed = [check_run(f"pass-{index}") for index in range(14)]
        mixed = [check_run(f"pass-{index}") for index in range(11)]
        mixed.extend(
            (
                check_run("failure-1", conclusion="FAILURE"),
                check_run("failure-2", conclusion="FAILURE"),
                check_run("queued", "QUEUED", None),
            )
        )
        value = response(
            pull_request(84, review="APPROVED", checks=passed),
            pull_request(81, review="CHANGES_REQUESTED", checks=mixed),
            pull_request(77, draft=True, checks=[status_context("legacy", "FAILURE")]),
        )

        snapshot = parse_snapshot(value, "acme/widget")

        self.assertEqual(snapshot.repository, "acme/widget")
        self.assertEqual(snapshot.pull_requests[0].checks.label, "✓ 14/14")
        self.assertEqual(snapshot.pull_requests[0].review_label, "approved")
        self.assertEqual(snapshot.pull_requests[1].checks.label, "✕ 11/14")
        self.assertEqual(
            snapshot.pull_requests[1].checks.detail, "2 failed · 11 passed · 1 running"
        )
        self.assertEqual(snapshot.pull_requests[1].review_label, "changes requested")
        self.assertEqual(snapshot.pull_requests[2].state_label, "draft")

    def test_client_sends_one_bounded_graphql_request_with_bearer_auth(self):
        captured = []

        def open_request(request, timeout):
            captured.append((request, timeout))
            return Response(response(pull_request(1, checks=[check_run("test")])))

        with patch("urllib.request.urlopen", side_effect=open_request):
            snapshot = GitHubApi(timeout=7).pull_requests("secret-token", "acme", "widget", limit=5)

        self.assertEqual(len(snapshot.pull_requests), 1)
        request, timeout = captured[0]
        self.assertEqual(timeout, 7)
        self.assertEqual(request.get_header("Authorization"), "Bearer secret-token")
        self.assertNotIn("Authorization", request.headers)
        redirected = urllib.request.HTTPRedirectHandler().redirect_request(
            request,
            None,
            302,
            "Found",
            {},
            "https://example.test/elsewhere",
        )
        self.assertIsNotNone(redirected)
        self.assertIsNone(redirected.get_header("Authorization"))
        payload = json.loads(request.data)
        self.assertEqual(payload["variables"], {"owner": "acme", "name": "widget", "limit": 5})
        self.assertIn("statusCheckRollup", payload["query"])
        self.assertIn("reviewDecision", payload["query"])

    def test_total_open_count_is_retained_when_the_configured_view_is_limited(self):
        snapshot = parse_snapshot(response(pull_request(1), total_count=84), "acme/widget")

        self.assertEqual(snapshot.open_count, 84)
        self.assertEqual(len(snapshot.pull_requests), 1)

    def test_aggregate_rollup_prevents_a_truncated_check_list_from_claiming_success(self):
        value = response(
            pull_request(2, checks=[check_run(f"pass-{index}") for index in range(100)])
        )
        rollup = value["data"]["repository"]["pullRequests"]["nodes"][0]["statusCheckRollup"]
        rollup["state"] = "FAILURE"
        rollup["contexts"]["totalCount"] = 101

        checks = parse_snapshot(value, "acme/widget").pull_requests[0].checks

        self.assertEqual(checks.state, "failure")
        self.assertEqual(checks.label, "✕ 101 checks")
        self.assertIn("100 of 101 shown", checks.detail)

    def test_auth_and_permission_errors_are_specific_without_echoing_responses(self):
        unauthorized = urllib.error.HTTPError(
            "https://api.github.com/graphql",
            401,
            "no",
            {},
            io.BytesIO(b'{"message":"secret server detail"}'),
        )
        with patch("urllib.request.urlopen", side_effect=unauthorized):
            with self.assertRaisesRegex(ApiError, "rejected the token") as caught:
                GitHubApi().pull_requests("bad-token", "acme", "widget")
        self.assertEqual(caught.exception.status, 401)
        self.assertNotIn("secret server detail", str(caught.exception))

    def test_graphql_errors_and_inaccessible_repository_fail_visibly(self):
        with self.assertRaisesRegex(ApiError, "repository acme/private"):
            parse_snapshot({"data": {"repository": None}}, "acme/private")
        with self.assertRaisesRegex(ApiError, "GraphQL error: denied"):
            parse_snapshot({"errors": [{"message": "denied\nnow"}]}, "acme/widget")

    def test_declared_and_streamed_response_sizes_are_bounded(self):
        with patch(
            "urllib.request.urlopen",
            return_value=Response({}, declared=MAX_RESPONSE_BYTES + 1),
        ):
            with self.assertRaisesRegex(ApiError, "4 MiB"):
                GitHubApi().pull_requests("token", "acme", "widget")

        oversized = Response({})
        oversized.headers = {}
        oversized.encoded = b"{" + b"x" * MAX_RESPONSE_BYTES + b"}"
        with patch("urllib.request.urlopen", return_value=oversized):
            with self.assertRaisesRegex(ApiError, "4 MiB"):
                GitHubApi().pull_requests("token", "acme", "widget")

    def test_untrusted_pull_request_urls_fall_back_and_malformed_reviews_are_safe(self):
        value = response(pull_request(9, checks=[check_run("safe")]))
        node = value["data"]["repository"]["pullRequests"]["nodes"][0]
        node["url"] = "https://github.com:444/acme/widget/pull/9"
        node["reviewDecision"] = {"malformed": True}

        pull = parse_snapshot(value, "acme/widget").pull_requests[0]

        self.assertEqual(pull.url, "https://github.com/acme/widget/pull/9")
        self.assertEqual(pull.review, "none")


if __name__ == "__main__":
    unittest.main()
