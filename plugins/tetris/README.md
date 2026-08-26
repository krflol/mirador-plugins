# Mirador Tetris

A complete, cross-platform Tetris game implemented as a bounded Mirador
external panel. Mirador remains the renderer and terminal owner; the plugin is
a deterministic game engine that consumes key, focus, resize, and tick messages
over protocol v1.

## Features

- all seven tetrominoes from a true seven-bag randomizer;
- Super Rotation System states and wall/floor kicks for both I and JLSTZ pieces;
- five-piece preview, hold with once-per-piece enforcement, and a ghost piece;
- gravity by level, soft and hard drops, 500 ms lock delay, and bounded lock resets;
- singles through Tetrises, T-spins and T-spin minis, combos, back-to-back bonuses,
  perfect clears, drop points, levels, and per-game statistics;
- automatic pause on focus loss or an undersized panel, plus manual pause, help,
  restart, and game-over states;
- persistent high score, best lines, best level, and games played in a small
  plugin-owned atomic JSON file; and
- adaptive one- or two-cell-wide board rendering using Mirador theme colours;
  panels shorter than 22 rows pack two playfield rows into each terminal row
  with coloured half blocks, so the complete board remains visible at 15 rows.

The game performs no network I/O, opens no PTY, embeds no terminal controls,
and runs no background process. Every frame is ordinary styled text that
Mirador wraps and clips.

## Requirements and installation

- Mirador 1.6.0 or a later host advertising external-panel protocol v1; and
- Python 3.10 or newer.

From the repository root:

```powershell
python -m venv .venv
.\.venv\Scripts\python -m pip install -e .\sdk\python
.\.venv\Scripts\python -m pip install -e .\plugins\tetris
```

On Linux or macOS, use `.venv/bin/python` and forward-slash paths.

## Mirador configuration

Windows:

```toml
[[plugins]]
id = "tetris"
command = ["C:\\path\\to\\mirador-plugins\\.venv\\Scripts\\mirador-tetris.exe"]

[plugins.config]
start_level = 1
show_ghost = true
watch_high_scores = true
```

On Linux or macOS the command is
`/path/to/mirador-plugins/.venv/bin/mirador-tetris`. An optional integer `seed`
makes the piece stream reproducible. An optional `state_file` overrides the
cross-platform record path.

Declare the plugin, restart Mirador, then enable `tetris` with the `w` picker.
The playing area needs at least 28 columns by 15 rows. At 15–21 rows it uses
the vertically compact half-block board; at 22 rows or more it automatically
switches to the full-height board. The game pauses and says what to resize when
the panel is smaller.

## Controls

| Key | Action |
| --- | --- |
| `Left` / `Right`, `a` / `d` | Move |
| `Down`, `s` | Soft drop |
| `Space` | Hard drop and lock |
| `Up`, `x` | Rotate clockwise |
| `z` | Rotate counter-clockwise |
| `c` | Hold or swap |
| `p`, `Esc` | Pause or resume |
| `r` | Restart |
| `h` | Toggle in-panel help |

The panel declares only those passive keys. It never captures arbitrary input,
never claims Mirador's status-bar keys, and never receives `Ctrl+C`; the first
`Ctrl+C` always exits Mirador.

## Scoring and timing

Line-clear values follow modern marathon scoring and are multiplied by the
current level: 100/300/500/800 for one through four lines, 400/800/1200/1600
for full T-spins, and 100/200/400 for T-spin minis. Difficult clears receive a
back-to-back multiplier, consecutive clears receive combo points, and perfect
clears receive the standard additional bonus. Soft-drop cells score one point
and hard-drop cells score two.

The level increases every ten lines from the configured starting level. Gravity
uses the modern exponential curve with a 20 ms lower bound so one tick can never
turn into unbounded work. Lock delay is 500 ms with at most fifteen movement or
rotation resets.

Records are non-secret plugin state. By default they live at
`%APPDATA%\mirador\plugins\tetris.json` on Windows,
`~/Library/Application Support/mirador/plugins/tetris.json` on macOS, or
`$XDG_DATA_HOME/mirador/plugins/tetris.json` on Linux. Only a completed new high
score is eligible for the native Watch Log; ordinary progress remains in the
panel.
