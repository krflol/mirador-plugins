# Mirador GitHub

A deliberately narrow GitHub pull-request dashboard for Mirador external-panel
protocol v1. One user-selected repository becomes one bounded panel: open pull
requests, rolled-up checks, current review decision, selected-PR details, and
only meaningful completed outcomes in Mirador's Watch Log.

## V1 scope

- one `owner/name` repository, selected in the panel and remembered as
  non-secret state, or explicitly pinned in config;
- an authenticated, type-to-filter picker for up to 100 recently updated
  repositories the viewer owns, collaborates on, or can access through an
  organization, with an exact `owner/name` fallback;
- up to 50 open pull requests, ordered by most recently updated, while the
  counter still reports the repository's complete open-PR total;
- draft/open state, check totals, and review decision in the list;
- failed/running/passed check details for the selected pull request;
- `j`/`k` selection, an expanded detail view, manual refresh, and opening the
  selected pull request in the system browser;
- one bounded GraphQL request per refresh, performed off the protocol thread;
- persisted non-secret outcome state so completed transitions can be detected
  across restarts; and
- no mutation API: no comments, labels, approvals, merges, reruns, or workflow
  dispatches.

The panel emits Watch Log messages only when an already-observed pull request
crosses into one of these completed states:

```text
widget #81: CI passed
widget #84: review approved
```

Pending checks, failed checks, refresh failures, new pull requests, and an
initial already-green snapshot do not create Watch Log traffic.

## Requirements and installation

- Mirador 1.6.0 or a later host advertising external-panel protocol v1;
- Python 3.10 or newer; and
- HTTPS access to `api.github.com`.

The plugin and Python SDK use only the standard library. GitHub CLI is optional.

From the repository root:

```powershell
python -m venv .venv
.\.venv\Scripts\python -m pip install -e .\sdk\python
.\.venv\Scripts\python -m pip install -e .\plugins\github
```

On Linux or macOS, use `.venv/bin/python` and forward-slash paths.

## Mirador configuration

```toml
[[plugins]]
id = "github"
command = ["C:\\path\\to\\mirador-plugins\\.venv\\Scripts\\mirador-github.exe"]

[plugins.config]
refresh_seconds = 60
max_pull_requests = 20
watch_checks = true
watch_reviews = true
```

Declare the plugin, restart Mirador, and enable `github` with the `w` picker.
After authentication, the panel loads a bounded repository picker. Type any
part of an owner or repository name to filter, use the arrow keys, and press
Enter. The non-secret choice is remembered. Press `g` later to reopen the
picker without leaving the dashboard.

For a permanently pinned panel, or for several repository panels, set
`repository = "owner/project"` in each declaration. A pinned panel omits the
runtime repository control. V1 never scans an account or organization. Give
interactive declarations distinct `state_file` paths if you configure more
than one without pinning them.

Optional settings are:

| Setting | Default | Bound |
| --- | --- | --- |
| `repository` | selected in panel | optional `owner/name` pin |
| `refresh_seconds` | `60` | 30–3600 seconds |
| `max_pull_requests` | `20` | 1–50 open PRs |
| `timeout_seconds` | `15` | 1–60 seconds |
| `token_env` | `GITHUB_TOKEN` | environment-variable name |
| `use_gh_auth` | `true` | consume `gh auth token` when no environment token exists |
| `gh_command` | `["gh"]` | explicit argv prefix |
| `state_file` | platform data directory | non-secret outcome JSON |
| `watch_checks` / `watch_reviews` | `true` | completed outcome categories |

## Authentication and trust boundary

Authentication precedence is:

1. the configured token environment variable, with `GH_TOKEN` and
   `GITHUB_TOKEN` as standard fallbacks;
2. the token already managed by `gh auth login`, consumed through
   `gh auth token --hostname github.com`; then
3. a masked in-panel token form.

The in-panel value remains only in the plugin process and is cleared after
submission and shutdown. Tokens are never accepted in Mirador TOML, saved in
the plugin's state file, logged, placed in a frame, or sent to the Watch Log.
Mirador routes captured text and paste directly to the configured plugin
process; it does not interpret the credential.

A fine-grained token should be read-only and restricted to the selected
repository. Grant only the permissions GitHub reports as necessary for the
pull requests, reviews, and status checks this GraphQL query reads. GitHub's
[GraphQL authentication guide](https://docs.github.com/en/graphql/guides/forming-calls-with-graphql#authenticating-with-graphql)
notes that public repositories are readable by fine-grained tokens and that a
classic token needs `public_repo` for public repositories. GitHub CLI can
manage a token without putting it in Mirador's environment.

The process is not a sandbox: this plugin intentionally connects to GitHub and
can launch an HTTPS pull-request URL in the default browser. Its network and
credential behavior belongs to this optional package, not Mirador core.

## Controls

| Key | Action |
| --- | --- |
| `j` / `k`, `Down` / `Up` | Select a pull request |
| `Enter` | Toggle expanded checks/details |
| `Esc` | Leave expanded details |
| `r` | Refresh now |
| `o` | Open the selected pull request in the default browser |
| `g` | Open the repository picker when the panel is not pinned in config |

Inside the repository picker, typing filters the visible list; the arrow keys,
PageUp/PageDown, and the mouse wheel move the selection. Enter chooses, Ctrl+U
clears the filter, Ctrl+R reloads, and Esc clears an active filter before
cancelling a switch.
When a repository is outside the returned list—or listing is unavailable—type
its exact `owner/name` and press Enter.

The normal panel is passive and claims only those keys. The login form uses
capture and paste while it is visibly active. Ctrl+C is never available to the
plugin and always exits Mirador.

## Bounds and state

Each request is one GraphQL response capped at 4 MiB. Repository discovery
retains at most 100 choices; a higher GitHub total is shown honestly in the
counter and exact `owner/name` remains available. V1 retains at most 50 pull
requests and the first 100 current check contexts per pull request. Work runs
on one bounded background queue, so GitHub latency never blocks Mirador's
protocol loop. GitHub's aggregate rollup remains authoritative when a detail
list is truncated, so an unseen 101st check cannot create a false `CI passed`
outcome.

Only the selected repository plus PR number, head SHA, check rollup state, and
review state are persisted. The selected repository is not a credential.
By default an interactive panel uses `github.json`; a pinned panel uses
`github-owner-repository.json`. The file lives under
`%APPDATA%\mirador\plugins` on Windows,
`~/Library/Application Support/mirador/plugins` on macOS, or
`$XDG_DATA_HOME/mirador/plugins` on Linux. It is capped at 64 KiB and written
atomically. It contains no token.
