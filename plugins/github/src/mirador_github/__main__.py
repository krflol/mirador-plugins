from mirador_plugin_sdk import run

from .plugin import GitHubPlugin


def main() -> None:
    raise SystemExit(run(GitHubPlugin()))


if __name__ == "__main__":
    main()
