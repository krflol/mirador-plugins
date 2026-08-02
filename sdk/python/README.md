# Mirador Python plugin SDK

This package implements Mirador's language-neutral JSON-lines panel protocol.
It is optional: Mirador does not import Python, inspect Python environments, or
depend on this package. A user opts in by installing a plugin and naming its
command in Mirador's config.

```python
from mirador_plugin_sdk import Frame, Line, Plugin, run


class Hello(Plugin):
    title = "Hello"

    def on_start(self, config, cwd):
        self.publish(Frame(lines=[Line.text("Hello from another process")]))


run(Hello())
```

Stdout belongs to the protocol and is guarded while the runtime is active. Use
`self.log(...)` or Python logging configured for stderr for diagnostics.
