# Mirador terminal plugin

An interactive shell presented through Mirador's optional process-plugin
protocol. The shell never runs on Mirador's UI thread. The plugin owns a PTY,
parses its VT output, and publishes bounded full-screen snapshots; Mirador
continues to own the actual terminal and render loop.

- Windows uses native ConPTY through `pywinpty`.
- Linux and macOS use a POSIX PTY through `ptyprocess`.
- `Enter` engages the shell and `Ctrl+G` returns keys to the dashboard.
- One `Ctrl+C` interrupts the child; a second consecutive `Ctrl+C` exits
  Mirador, preserving its unconditional escape hatch.

The plugin is deliberately not a Mirador dependency. See the repository README
for installation and config.
