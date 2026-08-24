from mirador_plugin_sdk import run

from .plugin import AudiobookshelfPlugin


def main() -> None:
    raise SystemExit(run(AudiobookshelfPlugin()))


if __name__ == "__main__":
    main()
