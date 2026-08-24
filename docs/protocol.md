# Protocol relationship

Mirador owns external panel protocol v1. Its proposed canonical specification
lives with the core change at
[`docs/plugin-protocol.md`](https://github.com/krflol/mirador/blob/feat/external-panels-v1/docs/plugin-protocol.md).
If the host proposal is accepted, the upstream Mirador copy becomes canonical;
this repository remains an SDK and plugin implementation, not a competing
definition of the contract.

This repository consumes that contract; it does not redefine it as a Python
API. `mirador_plugin_sdk.PROTOCOL_VERSION` is pinned to `1`, every session
negotiates that version before callbacks begin, and a mismatch fails visibly.

At a glance:

1. Mirador starts an explicitly configured argv with piped stdio.
2. Mirador sends `hello`; the plugin answers `ready` with the same version.
3. The host sends resize, focus, input, tick and shutdown events.
4. The plugin publishes complete, increasing-revision frame snapshots.
5. A rare `watch` message can hand a completed outcome to Mirador's Watch Log.
6. Stdout is protocol-only; stderr is diagnostic text.

Every line is a UTF-8 JSON object capped at 8 MiB. Input ownership is declared
in the newest frame and decided locally by Mirador, so the UI never blocks
waiting for a plugin. Ctrl+C is host-owned in every state and is not a protocol
message; plugins declare another ordinary chord for their own cancel action. A
A passive named key creates a conservative input barrier for three refresh
intervals, clamped to 100 ms through one second. Any valid frame acknowledges
it, even one whose revision cannot replace the retained snapshot. Paste and
mouse remain separately opt-in during the barrier. If no frame arrives before
the deadline, Mirador fails the panel instead of leaving the reader in a key
trap.

The core specification is the full contract, including startup, message-rate,
retention, rendering, credential and reserved-key bounds. This file only says
how the Python SDK relates to it; it does not create a second definition.
