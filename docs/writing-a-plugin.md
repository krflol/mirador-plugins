# Writing a Python panel

Subclass `Plugin`, implement callbacks, and publish immutable full frames. The
SDK uses only Python's standard library and serializes writes from background
threads, so a data reader can publish without sharing Mirador's UI thread.
The surface targets external-panel protocol v1, first released in Mirador
1.6.0; see the [canonical contract](protocol.md) before relying on a wire-level
detail.

```python
from mirador_plugin_sdk import Binding, Frame, InputPolicy, Line, Plugin, run


class Counter(Plugin):
    title = "Counter"
    refresh_ms = 100

    def __init__(self):
        super().__init__()
        self.value = 0

    def on_start(self, config, cwd):
        self.value = int(config.get("start", 0))
        self.draw()

    def on_key(self, event):
        if event.key == "Space":
            self.value += 1
            self.draw()

    def draw(self):
        self.publish(
            Frame(
                lines=(Line.text(str(self.value), fg="theme:accent", bold=True),),
                bindings=(Binding("Space", "increment", True),),
                input=InputPolicy(keys=("Space",)),
            )
        )


raise SystemExit(run(Counter()))
```

Available callbacks are `on_start(config, cwd)`, `on_resize(columns, rows)`,
`on_focus(focused)`, `on_key(event)`, `on_paste(text)`, `on_mouse(event)`,
`on_tick()`, and `on_shutdown()`.

Use semantic colours such as `theme:text`, `theme:muted` and `theme:accent`
when content belongs to Mirador's visual language. Terminal-like content can
use `ansi:0` through `ansi:255`, named colours, or `#rrggbb`.

## Input policy

The policy in each frame is a capability grant:

- `keys=(...)` consumes selected canonical keys while the panel is passive;
- `capture=True` consumes every focused key;
- `paste=True` and `mouse=True` opt into those events.

Ctrl+C is never available to a plugin. Mirador owns it in every state so a
stuck user can always leave. Use a normal declared key such as `Ctrl+x` for a
plugin-specific cancel operation. Passive panels also cannot claim Mirador's
navigation and status-bar keys; capture suspends the ordinary globals exactly
as it does for an in-tree editor, but never Ctrl+C.

Declare only events the current state can actually use. Mirador evaluates the
latest policy synchronously and never calls into Python to ask whether a global
key should fire. A named passive key establishes a bounded input barrier until
your next valid frame arrives, so publish after handling one; this prevents
rapid keyboard input from escaping while the plugin changes modes
asynchronously. The barrier lasts three refresh intervals, clamped to 100 ms
through one second, and it never grants paste or mouse unless the latest frame
already opted into those event classes. Missing the deadline fails the panel,
so a passive handler must always acknowledge its action with a frame.

## Background work

Network reads, file reads, subprocess waits and other blocking operations
belong on plugin-owned threads. `publish()` is thread-safe. Prefer complete
snapshots at a bounded cadence; Mirador coalesces them again on its reader side,
but avoiding useless serialization is still the plugin's responsibility.

Use `self.log(...)` for diagnostics. The SDK reserves stdout and turns an
ordinary `print()` into a visible fatal error before it can corrupt the stream.

Use `self.watch(...)` only for a completed outcome the reader would want even
if they never looked at your panel. Mirador supplies the time and source and
places the single-line text in its native Watch Log. Progress belongs in a
frame; logging every update would turn the Watch Log into an inbox.
