# mirador-plugins

An experimental Python SDK and user-owned panels for Mirador's released,
language-neutral external-panel protocol.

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
    ├── mirador-process-watch (dashboard-native process observer)
    ├── mirador-github (pull requests + completed outcomes)
    ├── mirador-terminal (unsupported historical PTY boundary experiment)
    │   ├── ConPTY via pywinpty on Windows
    │   └── POSIX PTY via ptyprocess on Linux/macOS
    └── mirador-audiobookshelf (service client + external media player)
```

The protocol is language-neutral. Python is one SDK, not the plugin model, and
a plugin can implement the JSON-lines contract without using anything here.

## Compatibility

[Mirador 1.6.0](https://github.com/jchultarsky/mirador/releases/tag/v1.6.0)
is the first release with external panels. These packages implement
[protocol v1](https://github.com/jchultarsky/mirador/blob/v1.6.0/docs/plugin-protocol.md),
which Mirador now treats as a compatibility commitment. Runtime compatibility
is negotiated by the protocol number rather than by parsing the host's package
version: use Mirador 1.6.0 or a later release that advertises protocol v1.

| Component | Released protocol status |
| --- | --- |
| Python SDK | Protocol v1 |
| Process watcher | Supported protocol-v1 widget |
| GitHub pull requests | Supported protocol-v1 widget |
| Audiobookshelf client | Supported protocol-v1 widget |
| Terminal experiment | Unsupported boundary experiment; PTYs are outside the v1 contract |

## Included packages

- `sdk/python`: a standard-library-only, typed SDK with thread-safe snapshot
  publishing and callback dispatch.
- `plugins/terminal`: the historical boundary experiment that led to this
  design. It proxies a PTY and is explicitly outside Mirador's supported panel
  contract; no core behavior or compatibility is promised for it.
- `plugins/process-watch`: a non-interactive command runner with bounded
  output, duration and exit reporting, cancellation, and native Watch Log
  completion events. It uses no PTY and never claims arbitrary keys or Ctrl+C.
- `plugins/github`: a read-only, single-repository pull-request dashboard with
  rolled-up checks, review decisions, bounded background GraphQL refreshes,
  ephemeral authentication, and completed-outcome Watch Log events.
- `plugins/audiobookshelf`: an intentionally out-of-core client that browses
  an Audiobookshelf-compatible library, controls playback through a private
  local mpv IPC channel, and synchronizes listening progress. Credentials stay
  in the plugin process and catalog/network work stays off the UI loop.

The terminal experiment uses native ConPTY through `pywinpty` on Windows and a
POSIX PTY through `ptyprocess` on Linux and macOS. It remains here as evidence
and as user-owned code, not as a request that Mirador support PTYs, terminal
semantics or multiplexer behavior.

## Install from a checkout

Create a dedicated virtual environment so the optional dependency remains
contained in this repository.

On Windows PowerShell:

```powershell
python -m venv .venv
.\.venv\Scripts\python -m pip install -e .\sdk\python
.\.venv\Scripts\python -m pip install -e .\plugins\process-watch
.\.venv\Scripts\python -m pip install -e .\plugins\github
.\.venv\Scripts\python -m pip install -e .\plugins\audiobookshelf
```

On Linux or macOS:

```sh
python3 -m venv .venv
.venv/bin/python -m pip install -e ./sdk/python
.venv/bin/python -m pip install -e ./plugins/process-watch
.venv/bin/python -m pip install -e ./plugins/github
.venv/bin/python -m pip install -e ./plugins/audiobookshelf
```

Then declare the installed command in Mirador 1.6.0 or a later host advertising
protocol v1. Commands are argv arrays, not shell strings.

### Historical terminal experiment (unsupported)

This configuration is retained to make the original boundary test
reproducible. It is not an example of the supported Mirador v1 widget contract;
use tmux or zellij for terminal hosting.

Install it separately only if you deliberately want to reproduce that
experiment:

```powershell
.\.venv\Scripts\python -m pip install -e .\plugins\terminal
```

On Linux or macOS, use
`.venv/bin/python -m pip install -e ./plugins/terminal` instead.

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
back to the dashboard. `Ctrl+X` writes the child-side interrupt byte. Ctrl+C is
never offered to this or any other plugin; it always exits Mirador.

### Process watcher

The maintainer-proposed narrower tool is included as an independent second
plugin: run a command without a shell or PTY, observe bounded output, and put
its completed outcome in Mirador's Watch Log.

```toml
[[plugins]]
id = "project-checks"
command = ["C:\\path\\to\\mirador-plugins\\.venv\\Scripts\\mirador-process-watch.exe"]

[plugins.config]
name = "Project checks"
command = ["cargo", "test", "--all-targets"]
cwd = "C:\\path\\to\\project"
autostart = false
output_lines = 500
# environment = { NO_COLOR = "1" }
```

The same declaration works on Linux and macOS with the virtual environment's
`bin/mirador-process-watch` path and a native path for `cwd`. Press `r` to run,
`x` to stop, and the arrow or page keys to inspect retained output. Stdin is
closed deliberately: a command that prompts is a terminal use case, not an
observer use case.

### GitHub pull requests

The read-only GitHub panel follows one repository chosen by its user. It
shows open pull requests, rolled-up CI, review decisions and check details, and
hands only completed CI/review transitions to Mirador's Watch Log.

```toml
[[plugins]]
id = "github"
command = ["C:\\path\\to\\mirador-plugins\\.venv\\Scripts\\mirador-github.exe"]

[plugins.config]
refresh_seconds = 60
```

Authentication comes from `GH_TOKEN` / `GITHUB_TOKEN`, an existing
`gh auth login`, or a masked ephemeral form inside the panel. Credentials are
never valid config fields and are never saved. Enable `github` with the `w`
picker, authenticate, then choose from the searchable repository list. Press
`g` later to switch; an exact `owner/project` entry remains available for
repositories outside the bounded list. Users who want a permanently pinned or
multi-panel layout can still put `repository = "owner/project"` in each
declaration. See
[the GitHub plugin guide](plugins/github/README.md) for read-only token
permissions, controls, bounds, and Watch Log semantics.

### Audiobookshelf client

The Audiobookshelf plugin is deliberately useful and deliberately outside Mirador's
core identity. Media-service authentication, streaming formats, playback
engines, chapters, speed controls, and sleep timers should not become Mirador
dependencies. The external-panel boundary still lets the result look and
behave like a native dashboard panel.

Install [mpv](https://mpv.io/) separately and make it available on `PATH`.
The panel presents its own username/password form; the password and returned
token remain in the plugin process and are never saved. An inherited
`MIRADOR_AUDIOBOOKSHELF_TOKEN` is an optional unattended alternative. Do not
put credentials in Mirador's TOML.

```toml
[[plugins]]
id = "audiobooks"
command = ["C:\\path\\to\\mirador-plugins\\.venv\\Scripts\\mirador-audiobookshelf.exe"]

[plugins.config]
server = "http://books.example.test:13378"
mpv_command = ["mpv"]
catalog_limit = 500
```

The equivalent macOS/Linux command lives at
`.venv/bin/mirador-audiobookshelf`. Enable `audiobooks` with Mirador's `w`
picker. See [the plugin guide](plugins/audiobookshelf/README.md) for controls,
token authentication, pagination bounds, and state behavior.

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
python -m unittest discover -s plugins/process-watch/tests -v
python -m unittest discover -s plugins/github/tests -v
python -m unittest discover -s plugins/audiobookshelf/tests -v
```

See [docs/protocol.md](docs/protocol.md) for the wire contract and
[docs/writing-a-plugin.md](docs/writing-a-plugin.md) for the Python surface.
