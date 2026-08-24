# Mirador terminal plugin

The historical boundary experiment that motivated Mirador's optional process
protocol. It is intentionally outside the supported v1 panel contract: Mirador
does not provide or promise PTY, shell, signal-forwarding, scrollback or
multiplexer semantics. Bugs and dependencies here belong to this repository,
not Mirador core.

It can be reproduced with Mirador 1.6.0's protocol-v1 host, but it is not a
supported protocol-v1 widget: the released contract deliberately provides no
PTY or raw-terminal capability.

The plugin owns a PTY, parses its VT output, and publishes bounded snapshots;
Mirador continues to own the actual terminal and render loop.

- Windows uses native ConPTY through `pywinpty`.
- Linux and macOS use a POSIX PTY through `ptyprocess`.
- `Enter` engages the shell and `Ctrl+G` returns keys to the dashboard.
- `Ctrl+X` writes an interrupt byte to the child. `Ctrl+C` is always retained
  by Mirador and exits immediately.

The plugin is deliberately not a Mirador dependency. See the repository README
for installation and config.
