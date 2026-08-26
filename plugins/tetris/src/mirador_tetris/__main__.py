from mirador_plugin_sdk import run

from .plugin import TetrisPlugin


def main() -> None:
    raise SystemExit(run(TetrisPlugin()))


if __name__ == "__main__":
    main()
