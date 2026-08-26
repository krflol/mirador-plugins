"""Optional, bounded acquisition of the token already managed by GitHub CLI."""

from __future__ import annotations

import subprocess
import sys
from collections.abc import Sequence

MAX_TOKEN_BYTES = 4 * 1024


class AuthError(RuntimeError):
    """No usable ephemeral token could be obtained from GitHub CLI."""


def token_from_gh(command: Sequence[str], timeout: float) -> str:
    # This plugin deliberately targets api.github.com only. Pin the CLI lookup
    # to the matching host instead of accepting whichever GitHub host happens
    # to be the user's default.
    argv = [*command, "auth", "token", "--hostname", "github.com"]
    creation_flags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if sys.platform == "win32" else 0
    try:
        result = subprocess.run(  # noqa: S603 - the argv is explicit user configuration
            argv,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            check=False,
            timeout=min(30.0, max(1.0, timeout)),
            creationflags=creation_flags,
        )
    except FileNotFoundError:
        raise AuthError("GitHub CLI was not found; paste a token below") from None
    except subprocess.TimeoutExpired:
        raise AuthError("GitHub CLI authentication timed out; paste a token below") from None
    except OSError:
        raise AuthError("GitHub CLI could not be started; paste a token below") from None
    if result.returncode != 0:
        raise AuthError("GitHub CLI is not signed in; run `gh auth login` or paste a token below")
    if len(result.stdout) > MAX_TOKEN_BYTES:
        raise AuthError("GitHub CLI returned an invalid token")
    try:
        token = result.stdout.decode("utf-8").strip()
    except UnicodeDecodeError:
        raise AuthError("GitHub CLI returned an invalid token") from None
    if not token or any(character.isspace() for character in token):
        raise AuthError("GitHub CLI returned an invalid token")
    return token
