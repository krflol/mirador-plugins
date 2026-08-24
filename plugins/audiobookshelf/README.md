# Mirador Audiobookshelf

An intentionally out-of-core but well-behaved Mirador panel: browse an
Audiobookshelf-compatible library, resume a book, control playback, navigate
chapters, adjust speed, set a sleep timer, and synchronize listening progress.

The plugin does not decode audio. It controls a separately installed `mpv`
process through mpv's local JSON IPC: a private Unix socket on macOS/Linux or a
random named pipe on Windows. Stream tokens are sent over that channel and do
not appear in mpv's process arguments.

## Requirements

- Mirador 1.6.0 or a later host advertising external-panel protocol v1;
- Python 3.10 or newer;
- `mpv` available on `PATH`, or an explicit `mpv_command`; and
- an Audiobookshelf-compatible server reachable from this machine.

Install the SDK and plugin from the repository root:

```powershell
python -m venv .venv
.\.venv\Scripts\python -m pip install -e .\sdk\python
.\.venv\Scripts\python -m pip install -e .\plugins\audiobookshelf
```

Use `.venv/bin/python` and forward-slash paths on macOS or Linux.

## Sign in

The panel opens with a username/password form. `Tab` changes fields, `Enter`
moves to the password field or signs in, and typing or paste works in either
field. The password is masked, cleared after submission, and never written to
plugin state or Mirador config. A rejected login returns to the form with the
password empty.

For an unattended launch, an existing access token may instead be inherited
through `MIRADOR_AUDIOBOOKSHELF_TOKEN`. Direct `token`, `username`, and
`password` configuration keys are rejected so the main Mirador config remains
safe to share.

## Mirador configuration

```toml
[[plugins]]
id = "audiobooks"
command = ["C:\\path\\to\\mirador-plugins\\.venv\\Scripts\\mirador-audiobookshelf.exe"]

[plugins.config]
server = "http://books.example.test:13378"
mpv_command = ["mpv"]
refresh_seconds = 300
catalog_limit = 500
```

Catalog refreshes use Audiobookshelf's minified, zero-based pagination in
50-title pages. Each response remains capped at 8 MiB and `catalog_limit`
remains capped at 500, so a large server cannot make a refresh unbounded.

Declare the plugin, restart Mirador, then enable `audiobooks` with the `w`
picker. A declaration alone does not start the process.

## Controls

- On the login form, `Tab` changes fields, `Enter` advances or signs in, and
  `Ctrl+U` clears the active field.
- `Up`/`Down`, `j`/`k`, page and edge keys navigate the catalog.
- `[`/`]` switch audiobook libraries.
- `/` searches the loaded catalog; paste is accepted only while searching.
- `Enter` starts or resumes the selected book.
- `Space` pauses or resumes.
- `Left` rewinds 10 seconds; `Right` advances 30 seconds.
- `p`/`n` move between chapters.
- `-`/`+` change playback speed from 0.5x through 3.0x.
- `z` cycles a 15, 30, or 60 minute sleep timer.
- `s` stops playback and closes the server play session.
- `r` refreshes the catalog.

Ctrl+C is never claimed. Removing the panel or exiting Mirador stops its mpv
child after atomically journaling the latest non-secret listening position.
