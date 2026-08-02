# mirador-plugins

Experimental external panels and a Python SDK for Mirador's language-neutral
process protocol.

This repository is intentionally separate from Mirador. Installing Mirador
does not install Python, this SDK, a PTY library, or any plugin. Mirador does
not scan Python environments or attempt to load entry points. A user crosses
that boundary explicitly by installing a command, declaring it in config, and
placing its id in the layout.

That separation is the design:

```text
mirador (Rust, no Python dependency)
    │ explicit argv + JSON Lines over stdio
    ▼
optional plugin process
    ├── mirador-plugin-sdk (Python convenience layer)
    └── mirador-terminal (first proof of the contract)
            ├── ConPTY via pywinpty on Windows
            └── POSIX PTY via ptyprocess on Linux/macOS
```

The protocol is language-neutral. Python is one SDK, not the plugin model, and
a plugin can implement the JSON-lines contract without using anything here.

## Included packages

- `sdk/python`: a standard-library-only, typed SDK with thread-safe snapshot
  publishing and callback dispatch.
- `plugins/terminal`: an interactive terminal with a background PTY reader,
  a 60 fps coalescing publisher, VT emulation, styled cells, cursor state,
  bracketed paste, scrollback, and bounded input through the host.

The terminal uses native ConPTY through `pywinpty` on Windows and a POSIX PTY
through `ptyprocess` on Linux and macOS. PTY output never writes to Mirador's
real terminal; the plugin sends snapshots and Mirador remains the sole renderer.

## Install from a checkout

Create a dedicated virtual environment so the optional dependency remains
contained in this repository.

On Windows PowerShell:

```powershell
python -m venv .venv
.\.venv\Scripts\python -m pip install -e .\sdk\python
.\.venv\Scripts\python -m pip install -e .\plugins\terminal
```

On Linux or macOS:

```sh
python3 -m venv .venv
.venv/bin/python -m pip install -e ./sdk/python
.venv/bin/python -m pip install -e ./plugins/terminal
```

Then declare the installed command in a Mirador build that supports external
panels. Commands are argv arrays, not shell strings.

Windows:

```toml
[[plugins]]
id = "terminal"
command = ["C:\\path\\to\\mirador-plugins\\.venv\\Scripts\\mirador-terminal.exe"]

[plugins.config]
scrollback = 2000
command = ["cmd.exe", "/Q"]
```

Linux or macOS:

```toml
[[plugins]]
id = "terminal"
command = ["/path/to/mirador-plugins/.venv/bin/mirador-terminal"]

[plugins.config]
scrollback = 2000
# Omit command to use $SHELL, or name an argv explicitly:
# command = ["/bin/zsh", "-l"]
```

Finally add `{ widget = "terminal", width = 50 }` to a layout row, or toggle
it through Mirador's `w` picker. Merely declaring the command does not start it.

Inside the panel, `Enter` engages the shell and `Ctrl+G` gives the keyboard
back to the dashboard. The first `Ctrl+C` interrupts the PTY child and locally
disarms the plugin; a second consecutive `Ctrl+C` exits Mirador. Any other
terminal input rearms the interrupt.

## Trust boundary

A plugin command is arbitrary code running with your user permissions. The
process boundary protects Mirador's UI loop from crashes, blocking I/O, and
unbounded queues; it is not a sandbox. Review a plugin before adding its
command to your config.

Stdout belongs exclusively to protocol messages. Plugins should send logs to
stderr, which Mirador retains as a bounded diagnostic tail.

## Develop and test

The test suite uses only `unittest` and runs on all three operating-system
families in CI:

```sh
python -m unittest discover -s sdk/python/tests -v
python -m unittest discover -s plugins/terminal/tests -v
```

See [docs/protocol.md](docs/protocol.md) for the wire contract and
[docs/writing-a-plugin.md](docs/writing-a-plugin.md) for the Python surface.
