# Mirador process watcher

A deliberately non-terminal panel for long-running commands. It launches one
explicit argv with no shell and no PTY, shows bounded combined output while it
runs, reports elapsed time and exit status, and sends the completed outcome to
Mirador's native Watch Log.

This is the narrow dashboard-native counterpart to `mirador-terminal`:

- it cannot accept prompts or provide a shell;
- it never captures arbitrary keys or Mirador's `Ctrl+C` escape hatch;
- commands run on background threads and cannot block Mirador's UI;
- `r` runs again, `x` stops a running process, and the usual navigation keys
  inspect retained output.

See the repository README for installation and configuration.
