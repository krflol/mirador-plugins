from mirador_plugin_sdk import run

from .plugin import ProcessWatchPlugin


def main() -> None:
    raise SystemExit(run(ProcessWatchPlugin()))


if __name__ == "__main__":
    main()
