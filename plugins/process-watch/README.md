# Mirador process watcher

A deliberately non-terminal panel for long-running commands. It launches one
explicit argv with no shell and no PTY, shows bounded combined output while it
runs, reports elapsed time and exit status, and sends the completed outcome to
Mirador's native Watch Log.

Requires Mirador 1.6.0 or a later host advertising external-panel protocol v1.

This is the conservative dashboard-native process example:

- it cannot accept prompts or provide a shell;
- it never captures arbitrary keys or Mirador's `Ctrl+C` escape hatch;
- commands run on background threads and cannot block Mirador's UI;
- cancellation owns the whole process tree through a Windows Job Object or a
  POSIX process group, so stopped builds do not leave child tools behind;
- `r` runs again, `x` stops a running process, and the usual navigation keys
  inspect retained output.

See the repository README for installation and configuration.
