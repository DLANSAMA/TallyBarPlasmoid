# Optional integrations

Nothing here is required. The widget works without any of it; these are hooks for
data TallyBar cannot reach on its own.

Each one needs an edit **outside this repository**, so none of them are wired up
by installing the plasmoid — you have to opt in by hand.

## Claude Code `statusLine` capture (`claude_statusline.py`)

Captures Claude Code's **official** rate-limit data via its `statusLine` hook.

Since v2.1.x, Claude Code pipes the subscriber's real quota to the statusline
command on stdin — `rate_limits.five_hour` / `.seven_day` / `.spend_limit`, each
with `used_percentage` and a `resets_at` epoch
([Claude Code statusLine docs](https://code.claude.com/docs/en/statusline)). This script
records them to `~/.tallybar/claude_statusline.json` and prints a short line (or
forwards stdin to your existing status line via `--chain`) so it still works as a
status line.

**Packaged with every release.** The implementation ships inside the plasmoid at
`io.github.dlansama.tallybar/contents/code/claude_statusline.py` (installed under
`~/.local/share/plasma/plasmoids/io.github.dlansama.tallybar/contents/code/claude_statusline.py`),
so release users do not need to clone this repository. `integrations/claude_code/statusline_capture.py`
remains as a thin compatibility wrapper for existing repo-clone setups.

**Why it is worth wiring.** TallyBar's normal Claude path reads claude.ai with
your browser cookies, a route Cloudflare can rate-limit (403/429).
This route is official, needs no cookies, no network and no credentials of its
own: Claude Code simply hands over numbers it already has.

**It complements rather than replaces the cookie path.** `rate_limits` appears
only for Pro/Max subscribers, and only after a session's first API response — so
it goes quiet whenever Claude Code is not running. The capture is stamped with
its own `capturedAt` so a reading is never presented as fresher than it is.

**How the widget uses it.** Whenever the claude.ai cookie path produces no live
limits — a Cloudflare 403/429, a signed-out or locked-wallet session, or a
`--no-network` refresh — the Claude tab shows the captured Session and Weekly
windows instead of an error. A live cookie reading always wins (it also carries
the extra-usage and credit rows the statusline doesn't have). Windows whose reset
time has passed are dropped, captures older than 6 hours are ignored, and a
capture older than 15 minutes is marked "(cached)" in the tab's subtitle.

**In-widget setup (recommended).** Open **Settings → CLAUDE CODE STATUSLINE** inside
TallyBar to inspect whether the hook is configured, copy the exact JSON snippet for
your installed plasmoid path, or click **Configure Claude Code… → Apply** to update
`~/.claude/settings.json` atomically (saving `~/.claude/settings.json.bak` and
automatically chaining any existing `statusLine` command with `--chain`). TallyBar
never modifies `~/.claude/settings.json` unless you explicitly click **Apply**.

To wire it up manually, add to `~/.claude/settings.json`:

```json
{
  "statusLine": {
    "type": "command",
    "command": "python3 '/home/YOU/.local/share/plasma/plasmoids/io.github.dlansama.tallybar/contents/code/claude_statusline.py'"
  }
}
```

If you already have a custom statusLine command, pass it via `--chain` so stdin is
read once, captured for TallyBar, and forwarded verbatim to your existing command:

```json
{
  "statusLine": {
    "type": "command",
    "command": "python3 '/home/YOU/.local/share/plasma/plasmoids/io.github.dlansama.tallybar/contents/code/claude_statusline.py' --chain 'your-existing-statusline-command'"
  }
}
```

## `antigravity_cli/cli_statusline_capture.py`

Captures per-session token usage from the Antigravity CLI (`agy`) by acting as
its `statusLine` command: the CLI pipes a JSON telemetry context to that command
on every status update, and this script records the cumulative token counts into
`~/.tallybar/antigravity_cli_usage.json` in the same shape as the main ledger.

**This is a fallback.** Since the CLI began writing plaintext trajectory
databases, TallyBar reads CLI usage directly — and `agy` answers the same
language-server RPC the desktop app does, in-process. The statusline capture only
adds value for sessions predating that, and its entries are dropped whenever the
ledger already covers the same session.

To wire it up, point `~/.gemini/antigravity-cli/settings.json` at the script:

```json
{
  "statusLine": {
    "type": "command",
    "command": "/path/to/TallyBarPlasmoid/integrations/antigravity_cli/cli_statusline_capture.py"
  }
}
```

The script prints a short status string to stdout, so it still functions as a
statusline. It never raises — a statusline command that errors breaks the CLI's
status bar.

## TallyBar MCP server (`--mcp`)

Exposes TallyBar telemetry, spend summaries, active 5-hour billing blocks, and offline
cost history to AI coding agents (Claude Code, Cursor, Claude Desktop) over a
zero-dependency Python 3.11+ standard-library **stdio JSON-RPC 2.0 MCP** transport.

**Packaged with every release.** Open **Settings → INTEGRATIONS → TallyBar MCP server**
inside TallyBar to inspect whether an MCP client config references TallyBar and click
**Copy snippet** for the ready-to-paste JSON block pointing at your installed
`backend.py --mcp`. TallyBar never edits external editor or agent config files.

### Client configuration

Add the snippet to `~/.claude.json` (Claude Code), `~/.cursor/mcp.json` (Cursor), or
`~/.config/Claude/claude_desktop_config.json` (Claude Desktop):

```json
{
  "mcpServers": {
    "tallybar": {
      "command": "python3",
      "args": [
        "/home/YOU/.local/share/plasma/plasmoids/io.github.dlansama.tallybar/contents/code/backend.py",
        "--mcp"
      ]
    }
  }
}
```

If `~/.local/bin` is on your client's `PATH` (installed via `make install` or
`make install-cli`), you can also use the `tallybar` CLI wrapper directly:

```json
{
  "mcpServers": {
    "tallybar": {
      "command": "tallybar",
      "args": ["--mcp"]
    }
  }
}
```

### Exposed read-only tools

All four tools are strictly read-only, scrub credentials from every error message, and
never trigger desktop KWallet prompts (optional live refreshes force `--background`).

| Tool | Parameters | Description |
|---|---|---|
| `tallybar_snapshot` | `provider?` (`codex`\|`claude`\|`gemini`\|`antigravity`\|`grok`\|`copilot`\|`cursor`), `refresh?` (`boolean`, default `false`) | Returns cached provider quotas, limits, statuses, and cost summaries from `load_snapshot` (no network by default). Set `refresh: true` for a non-interactive background refresh. |
| `tallybar_cost` | `provider?`, `date_from?` (`YYYY-MM-DD`), `date_to?` (`YYYY-MM-DD`), `granularity?` (`day`\|`month`), `group_by?` (`provider`\|`project`\|`session`), `project?` | Returns structured pay-per-use spend and token summaries matching `backend.py --cost --format json`. |
| `tallybar_blocks` | `provider?` | Returns active 5-hour billing blocks, hourly burn rates, and projected block costs matching `backend.py --blocks --format json`. |
| `tallybar_cost_history` | `provider` (required), `mode?` (`day`\|`week`\|`month`, default `week`), `date?` (`YYYY-MM-DD`, default today) | Queries local historical cost and token buckets offline from local caches and `cost_archive.json`. |

