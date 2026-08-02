from mirador_plugin_sdk import run

from .plugin import TerminalPlugin


def main() -> None:
    raise SystemExit(run(TerminalPlugin()))


if __name__ == "__main__":
    main()
