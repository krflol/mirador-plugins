"""GitHub pull-request dashboard for Mirador external panels."""

from .api import ApiError, GitHubApi
from .models import Check, CheckSummary, PullRequest, RepositorySnapshot
from .plugin import GitHubPlugin

__all__ = [
    "ApiError",
    "Check",
    "CheckSummary",
    "GitHubApi",
    "GitHubPlugin",
    "PullRequest",
    "RepositorySnapshot",
]
