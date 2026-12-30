# Changelog

Notable changes to TallyBar. Format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/); versions follow
[Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

### Added
- Antigravity model enum and pricing updates for Gemini 4 (Carbon, Neon, Hydrogen), un-numbered Gemini Carbon/Neon/Hydrogen/Helium picker names, and image models (`gemini-3.1-flash-image`, `nano-banana-3`), unwrapping `Orchestrator (<Model>)` aliases to price at the underlying model while keeping distinct labels, and scheduling Carbon's intro-to-list rate transition on `2026-12-01` via `LIST_RATE_FROM`.
- Per-provider labeled account switcher with parallel tracking (`accounts` and `activeAccountId` in `config.json`, up to 5 accounts per provider): configure multiple labeled accounts per cookie-backed provider (`Claude`, `Gemini`, `Codex`) under **ACCOUNTS** in Settings with per-account browser profile pinning or independent manual cookie imports (`<provider>:<account_id>` in `0600` `~/.tallybar/manual_cookies.json`, automatically migrating legacy flat entries to `<provider>:default`). All configured accounts refresh in parallel during `build_snapshot`, emit an `accounts` array alongside top-level mirrored active-account fields, and track status, depletion/reset, and threshold desktop notifications independently with account labels in multi-account alert titles. When a provider has 2+ accounts, an inline accent-tinted account switcher pill and dropdown menu in `ProviderHeader` / `FullRepresentation` switches instantly from the cached snapshot without triggering a network refresh.
- Native **OpenRouter** and **OpenCode** provider tabs with expanded LiteLLM pricing coverage:
  - **OpenRouter** fetches account credits (`/api/v1/credits`) and API key spend limits (`/api/v1/auth/key`) using `OPENROUTER_API_KEY` or a `0600` credential file (`~/.tallybar/openrouter_key`) managed in Settings (**OPENROUTER API KEY**) or via `--set-openrouter-key` / `--clear-openrouter-key`, with key values masked in diagnostics and skipped under `--no-network`.
  - **OpenCode** parses local session files under `~/.local/share/opencode/storage/` (`$XDG_DATA_HOME/opencode/storage/`) with incremental sharded caching and deadline checkpointing, wired into local cost summaries, All AI totals, and historical cost navigation, and stays hidden automatically when no OpenCode sessions exist.
  - Expanded the LiteLLM pricing cache (`PRICING_CACHE_VERSION = 4`) to include `openrouter` and major routed upstream providers (`deepseek`, `mistral`, `cohere`, `qwen`/`dashscope`, `perplexity`, `meta_llama`, `moonshot`, `minimax`, `zhipu`) while keeping `openrouter/*` keys distinct from direct provider bare keys.
- Stdlib-only stdio JSON-RPC 2.0 **MCP server** mode (`tallybar --mcp` / `backend.py --mcp`)
  exposing six tools for AI coding agents (Claude Code, Cursor, Claude Desktop):
  `tallybar_headroom` (a small per-provider pacing verdict that reads `unknown` rather than
  `ok` when the reading is stale, failing or missing), `tallybar_cost`, `tallybar_blocks`,
  `tallybar_cost_history`, `tallybar_snapshot` and `tallybar_doctor`. Results are scrubbed
  of credentials and of the home directory, refreshes are opt-in and non-interactive, plus a read-only
  **TallyBar MCP server** status card and `Copy snippet` action in **Settings → INTEGRATIONS**.
- Global **Browser profile** pinning in Settings (`browserProfile` in `config.json`): pin
  TallyBar to a single discovered browser profile so Gemini, Google One, Claude, and Codex
  cookies are read only from that profile (skipping all other browser stores during refresh
  and naming the pinned profile in missing-cookie hints instead of silently falling back).
  In **Auto** mode, Gemini and Google One now rank candidate profiles by `gemini.google.com`
  and `one.google.com` activity before broad `google.com` cookies so routine Google browsing
  in another profile does not switch tracked accounts.
- Active 5-hour billing-block summary row and CLI `--blocks` view: TallyBar now tracks live 5-hour rolling block spend, token volume, hourly burn rate, projected 5-hour block cost (suppressed until at least 15 minutes have elapsed), and remaining time. Active windows anchor to each provider's remote 5-hour `resetAt` timestamp (`windowSource: "quota"`) when available and fall back to local timestamp-inferred 5-hour blocks (`windowSource: "inferred"`, matching ccusage across midnight, DST boundaries, and Antigravity's hour-granularity ledger). Surfaced inline above **Burn rate** in the Token usage popout (live mode across Day/Week/Month tabs, hidden in history mode), exported under `activeBlock` in `backend.py --cost --format json`, shown in `--format table` and `--format statusline`, and queryable via `backend.py --blocks`.
- Quota-reset desktop alerts: when a live, non-extra-usage limit reaches 100% and later resets to 20% or below, TallyBar sends one localized desktop notification so you know when to resume work. Rolling-window dips, stale cached readings, transient provider errors, and muted/hidden providers hold the depleted state without false alerts. A new **Quota reset alerts** toggle in Settings lets you enable or disable reset notifications independently while still tracking depleted state in the background.
- Per-provider data source selector in Settings (**DATA SOURCES**): choose `Auto`, `Browser`, `OAuth`, or `StatusLine` for Claude, `Auto`, `CLI`, or `Browser` for Codex, and `Auto`, `Billing`, `Local log`, or `Grok Bot` for Grok (`providerSources` in `~/.tallybar/config.json`). Selecting non-cookie sources skips browser cookie collection when no other enabled provider needs cookies, and Claude's `OAuth` choice displays Anthropic's terms notice as an explicit opt-in while preserving `claudeSignInFallback` in `Auto` mode.
- Read-only **INTEGRATIONS** status section in Settings (`diagnostics.integrations`) inspecting `claude_code/statusline_capture.py` and `antigravity_cli/cli_statusline_capture.py` (`Active`, `Stale`, `Waiting`, or `Not configured`) with a one-click **Copy snippet** button for each hook's JSON configuration — without modifying external CLI settings files.
- Historical cost navigation and CSV export in the Cost popout and CLI: step backward and
  forward across past days, weeks, and months (or jump back to Current) with keyboard-accessible
  controls, preserve the selected graph mode across popout reopens, copy the visible period as
  RFC 4180 CSV via **Copy CSV**, and query or export local cost history directly from the CLI
  (`backend.py --cost-history --provider <key> --mode <day|week|month> --date <YYYY-MM-DD>`
  and `backend.py --cost --format csv --from <YYYY-MM-DD> --to <YYYY-MM-DD> --granularity <day|month>`).
  `cost_archive.json` now uses backward-compatible schema v2 storing frozen per-day totals and
  top models for closed months.
- First-run provider auto-detection: when no provider list is saved in `config.json`,
  TallyBar shows only providers with live readings or local cost data (falling back to all
  five when none are active) and opens directly on the first active tab. Newly adopted
  tools appear automatically until you customize **SHOW PROVIDERS** in Settings.
- A compact `+` button at the right edge of the provider tab bar whenever fewer than all
  five providers are visible, opening Settings to show or hide tabs.
- An inline **Hide \<Provider\>** button on unconfigured first-run empty states (when more
  than one tab is visible), replacing the passive Settings hint.
- Providers that have never returned a live reading no longer show amber tab warning
  triangles, panel bad-status badges, or `NeedsAttention` status on first run; previously
  working providers still alert normally if they later hit `unauthorized` or `wallet-locked`.
- Warning pulse animations on the panel icon and usage bars now stop automatically when
  KDE Plasma disables animations (`Kirigami.Units.longDuration === 0`), and a new
  **Warning pulse animation** toggle in Settings lets you pause or resume pulsing at any time.
- A merged **All** overview tab (shown first whenever two or more providers are enabled) displays one compact row per enabled provider in your custom order, with provider-accent bars, pace ticks, live reset countdowns, and status cues. Clicking or pressing Enter on a row opens that provider's tab. When **All** is active, the panel indicator tracks the highest-pressure non-muted provider, Plasma attention watches all enabled non-muted providers, and the hover tooltip lists every enabled provider.
- Custom provider tab order is now preserved across restarts and config saves, with keyboard-accessible Move left/right controls under **SHOW PROVIDERS** and an **All** option under **OPENS ON** in Settings.
- Active provider service outages now appear inline as a clickable amber incident strip below
  the provider header (opening the provider's status page) and as a warning glyph with
  incident tooltip on affected non-muted tabs, even while cached limits are carried forward.
  Public status feeds (`status.claude.com`, `status.openai.com`, `status.x.ai`, and Google
  Apps Status for Gemini/Antigravity) are polled concurrently with zero credentials and cached
  for 5 minutes in `~/.tallybar/provider_status_cache.json`.
- Per-provider refresh: a compact refresh button in the provider header refreshes only the
  active provider (`backend.py --provider <key>`), skipping unrelated providers, unnecessary
  browser cookie reads, and the local cost scan while preserving cached entries and per-tab
  update ages. Full refreshes also skip providers hidden in Settings.
- A new **Quota display** setting (**Used** / **Remaining**) switches usage cards, provider
  tab preview bars, panel bars/pace text, and tooltips between consumed usage (`% used`) and
  remaining capacity (`% left`), inverting bar fills and pace markers while keeping warning
  pulses and desktop alerts keyed off consumed usage.
- Inline recovery actions and plain-language error messages: the degraded banner now shows a
  right-aligned **Unlock** or **Retry** chip with a full-message hover tooltip, the empty state
  offers a keyboard-accessible **Retry** button for recoverable errors, expired Claude Code
  OAuth hides the contradictory browser sign-in button, missing Codex CLI falls back to browser
  sign-in, Chromium cookie decryption failures report `cookie-decrypt-failed` instead of signed
  out, and provider errors avoid raw exceptions, `lsof` output, HTTP codes, and RPC jargon.
- The All AI footer row is now interactive: hovering shows a per-provider spend tooltip,
  clicking expands an inline per-provider breakdown sorted by spend (clicking a provider
  switches to its tab), and setting a monthly budget highlights near-budget (80–99%) and
  over-budget (≥100%) spend with a 3 px progress track.
- The Cost popout displays a **Budget pace** row below **Burn rate** when a monthly budget
  is configured, showing the active provider's projected share alongside the scoped All AI
  calendar-pace projection versus the monthly budget.
- Settings works from the keyboard: Tab and Shift+Tab move through every control, Space
  or Enter activates it, the arrow keys step along a row, and a focus ring shows where you
  are. The panel's right-click menu has a **Settings** entry that opens it directly.
- `backend.py --version` prints the widget version and the commit it was built from, and
  the diagnostics carry the same build stamp.
- A new **Opens on** row in Settings picks the tab the widget starts on, so the panel icon
  no longer falls back to Claude after every restart. Tap the chosen provider again to clear it.
- The 5-hour session row now says when it will run out at the current pace ("At this
  pace: runs out in 2h 10m", or "lasts to reset"), as the weekly rows already did. It
  stays blank for the first 15 minutes of a window and until 2% is used, because a
  burn rate read from so little swings too far to trust.
- The Claude tab can read its limits with Claude Code's own sign-in when the browser
  route has nothing. It is off until you switch on **Claude Code sign-in fallback** in
  Settings, because Anthropic's terms limit plan sign-in to its own apps. When on, it
  is used when there is no claude.ai cookie, a locked KWallet, a rejected session, or
  claude.ai rate-limiting. The browser route is still tried first, and the Claude Code
  statusLine capture remains the last resort. TallyBar only uses the access token
  Claude Code keeps in `~/.claude/.credentials.json`: it never renews it, never reads
  the refresh token and never writes the file. When that token has lapsed (about eight
  hours after Claude Code last ran) and there is no browser cookie either, the tab asks
  you to open Claude Code to renew it.
- Claude cost counts Claude desktop's Cowork and agent sessions, and transcripts kept
  under `$CLAUDE_CONFIG_DIR` or `~/.config/claude`. A transcript found in two places is
  counted once.
- Gemini cost reads the Gemini CLI's current `.jsonl` session files as well as the older
  `.json` ones, counting each message once.
- A reading that isn't fresh says how old it is, e.g. "Updated 3d ago (cached)", for
  carried-forward Claude, Gemini, Codex and Grok readings and for the Claude Code
  fallback.
- The cost section names any model billed at a neighbouring model's rate ("Estimated
  rate: …"), for every provider.
- Reset countdowns keep counting between refreshes instead of holding the text from the
  last fetch.
- A provider that is signed out or failing but still has local cost data shows its
  message and its sign-in or unlock button beside the cost section, and its tab is
  marked.
- A failed refresh says so in a one-line strip when the tab still has older values to
  show.

### Changed
- **Copilot** and **Cursor** are off by default, because reading them uses another app's
  sign-in token. Turn them on under **Settings → Show providers**; a setup where either has
  already worked keeps it on.
- The Settings flyout is now organized into three keyboard-navigable tabs (**Display**, **Alerts & Budget**, and **Advanced**) so every setting fits without vertical scrolling at standard desktop scale, while keeping the overlay scrollbar visible at rest when high-DPI scaling overflows. **MUTE ALERTS** now lives in **Alerts & Budget**, follows your visible providers and custom order, and only silences per-provider notifications and panel badges while keeping muted visible providers' spend in All-AI totals and monthly budgets.
- The cost scan runs in a background helper process. Refreshes no longer slow down while a
  large log history is read (reading browser sign-ins took up to five times longer while
  the scan ran), and a long first scan, or the first one after an update, keeps going
  between refreshes instead of starting over each time. Until it finishes, the widget says
  "First cost scan running" or "Cost scan still running" and shows the last totals.
- `make upgrade` refuses to replace an installed widget that has files, or a build
  commit, the source tree lacks (`FORCE=1` overrides), and `make install` upgrades an
  existing install instead of failing.
- Dollar amounts are written the same way everywhere, with no space after the sign
  (`$1,776.91`, `$559`, `$9.5K`).
- The cost flyout notes that its figures are estimates at list prices, not a bill.
- Grok and Grok Bot are one tab. All Grok products share a single weekly limit, so
  two tabs could show two different numbers for it. The Grok tab shows xAI's weekly
  bar with the week's split by product under it (for example "Grok Bot 53% · Grok
  Build 8%"), read from the same billing reply as the bar. Grok Bot's plan name,
  on-demand spend and prepaid line join the tab when the Grok Bot app is signed in,
  and its weekly bar stands in when the `grok` CLI isn't set up. A saved Grok Bot
  tab setting keeps the Grok tab on.
- When the `grok` CLI's sign-in has lapsed and only an old reading is left, the Grok tab
  shows Grok Bot's newer weekly bar and plan instead of the old number. The two apps
  share the limit.
- The Grok tab's cost figures say they cover Grok Build only: the "This week" line
  under the weekly bar and the cost card's heading. Grok Bot's share of the limit
  has no token history, so those figures leave it out.
- The cost scan is several times faster and writes far less. The Claude transcript
  cache used to be rewritten in full (about 150 MB with a long history) whenever a
  session was open; a refresh now writes about a kilobyte. The existing cache is
  converted on the first refresh, not rebuilt.
- "Last 30 days" covers 30 calendar days including today. It covered 31.
- Usage is priced at the rate in force on the day it happened. When an introductory
  price ends, earlier usage keeps the introductory rate instead of being re-priced.
- A cost scan that runs out of time keeps the last cost totals on screen, marked as
  older, instead of dropping every cost section. They are kept for the same day only.
- Offline prices added or corrected: Claude Fable 5.2 and Mythos 5.2, the original
  Claude Opus 4, the GPT-5.1 to 5.6 variants (Codex, Pro, Nano, Cyber) and Gemini 3
  Flash. A model with no exact price is no longer silently billed as a similar-named one
  without being named.
- A percentage below 100 never reads "100% used", small values read "<0.1% used"
  instead of zero, and the popup, tooltip and panel round the same way. Compact counts
  round the same way everywhere and reach trillions ("1.2T").
- "Runs out in…" waits until 5% of the window has passed before projecting.
- `backend.py --cost` marks its output degraded when the cost scan failed, and carries
  `stale` / `staleAsOf` on totals kept from an earlier scan.
- Deleting `config.json` resets settings. A damaged one is recovered from its backup
  and kept aside as `.corrupt`.

### Fixed
- The popup, Settings and Cost windows are readable under a light Plasma colour scheme: text, buttons, borders, banners, icons and provider accents follow the scheme instead of staying light-on-dark. Dark schemes look the same as before.
- The popup scrolls its tab strip to the selected provider when it opens. With more tabs than
  fit, a provider past the edge used to open with its own tab out of view.
- Tab moves past the greyed-out **Current** and next-period buttons in the Token usage popout.
  It used to bounce back to the previous-period button and never reach the chart.
- The Antigravity language server's loopback HTTPS certificate is now pinned against the
  certificates bundled in its executable before the CSRF token is sent, instead of
  accepting any certificate, and a pin failure suppresses plain-HTTP fallback for that server.
- Unchecked settings toggles, the unfocused custom monthly budget field, placeholder text, and
  keyboard focus rings on amber incident and degraded banners now meet WCAG 2.2 AA contrast
  requirements across dark surfaces by reusing `ActivateArea` and a shared `controlBorderColor`
  helper.
- A provider you have never set up no longer sends a desktop notification on the first
  refresh. Its tab says what is missing and that it can be hidden in Settings.
- Codex and Antigravity say what to do when the tool is missing or signed out: install the
  Codex CLI, run `codex login`, or open Antigravity and sign in, instead of "Codex isn't
  running" or a raw error. A Codex signed in with an API key is told that plan limits need
  a ChatGPT sign-in rather than that it is signed out. Antigravity tells "not installed"
  apart from "not running": the agy CLI keeps its sign-in in the system keyring, so an
  installed, signed-in Antigravity is no longer told to install it and sign in.
- Antigravity keeps its last reading through a brief cloud outage (a 15-minute grace, like
  Claude, Gemini and Codex) instead of switching to an error card on one failed refresh.
- Without PyGObject, Chrome sign-ins cannot be decrypted. The Claude and Gemini tabs now
  say to install it (python-gobject, python3-gi or python3-gobject) instead of asking you
  to sign in again, and no sign-in notification fires.
- A price list that failed to update, is more than a week old, or was never downloaded is
  now reported in the status line instead of costing silently at old or built-in rates.
  A price download that runs out of time is reported the same way, the status line says
  "built-in rates" when there is no saved price list to fall back on, and each failure is
  written to the system journal.
- **Opens on** names a hidden tab no more: when the saved choice is not an enabled
  provider, the widget opens on the first enabled one, and Settings shows that tab. The
  saved choice is kept, so enabling the provider again restores it.
- Claude cost left out the advisor model's tokens. A turn that consults an advisor reports
  that usage apart from its own, and TallyBar now counts it under the advisor's model at
  that model's rates, cache reads and writes included. The first refreshes after the
  update re-read the Claude history to pick it up; months already closed in the cost
  archive keep their recorded totals.
- The Codex tab showed no numbers on `codex` 0.167 and newer, which no longer accept the `untrusted`
  approval setting TallyBar asked for. TallyBar now starts it with `never`, which current releases accept.
- Antigravity counted old conversations as today's usage when their activity carried no
  timestamp, or when an old conversation was reopened. They now take their real day, and
  the existing history is corrected on the first refresh.
- Antigravity counted some desktop conversations twice.
- Antigravity billed Claude Opus 5.5 and Sonnet 5.5 at the Opus 5 and Sonnet 5 rates.
- One unreadable Antigravity timestamp no longer stops the cost section for every
  provider, and one provider's failing cost summary no longer drops the others.
- An Antigravity CLI conversation spanning several days keeps its days when the session
  ends, and usage older than the history window is not counted again as today's.
- A running Antigravity CLI session that TallyBar cannot read no longer holds back the
  last usage of every finished CLI session.
- Antigravity limit alerts no longer repeat on every refresh, and its weekly limits can
  raise the 80% weekly alert.
- Grok: a day that had partly rotated out of the CLI's log showed only what was left in
  the log. The larger archived figure now counts toward today, 7 and 30 days, the bars,
  the breakdown and the "This week" line.
- Claude: when claude.ai's usage endpoints fail or rate-limit, the tab keeps its last
  reading and backs off instead of going empty. The Claude Code fallback keeps the
  back-off and the credit balance too.
- A browser cookie store that could not be read in time is reported as a timeout, not
  as "sign-in needed", and no longer replaces the last good reading or raises an alert.
- Providers hidden in Settings no longer raise notifications.
- A stray non-UTF-8 byte in a Codex, Grok or Gemini log, or in one of TallyBar's own
  state files, no longer drops the cost sections.
- The widget no longer re-adopts old settings when it repaints a cached snapshot.
- First launch reads "Fetching usage data…" instead of "No usage data", and the panel
  badge and tab marks agree on which statuses count as a problem.
- Very large counts (999.5 billion and up) no longer hang the popup.
- `integrations/antigravity_cli/cli_statusline_capture.py` is now executable, matching
  the direct `"command"` path documented in `integrations/README.md`.
- A damaged `config.json` no longer loses your settings. The backup is put back in place at once; before, it was read a single time and the next save overwrote it with defaults.
- The monthly cost archive no longer shrinks when an AI tool deletes its old logs during the month: a recorded day keeps its figures, and a provider with no logs left keeps its month.

## [0.2.1] — 2026-11-05

### Changed
- The Claude tab uses Anthropic's new plan names: Max 20x shows as Ultra and Max 5x as
  Max. The name comes from claude.ai, or from Claude Code's sign-in when claude.ai
  can't be reached.
- Ultra accounts have no 5-hour limit, so the Claude tab no longer shows a "Not
  started" Session row for them. Max, Pro and the other plans still show it between
  sessions.
- Offline cost estimates know OpenAI's GPT-6.1 Sol and Terra, GPT-6 Sol, Luna and Astra,
  the GPT-5.6 models, and xAI's Grok 4.7. Before, they were billed at a neighbouring
  model's rate until the online price list loaded.
- A Grok Bot plan with no name from xAI reads "Grok week" instead of "SuperGrok week":
  xAI now sells plans that aren't SuperGrok.
- Antigravity shows a Google AI Plus plan by name when Google sends only its id.
- Codex shows ChatGPT's newer plans by name: Pro Lite, Go, Business, Edu (Plus and Pro),
  K-12 and others, instead of a raw id or the wrong plan.
- Grok Bot shows your plan's own name, including X subscriptions such as Premium, and
  a "Prepaid usage" line when a prepaid account has spent this month. Requests match
  Grok Bot 0.78.5.
- Gemini 4 Argon and the Gemini 3.6–3.8 Flash models switch from their introductory
  price to the list price on the day Google's offer ends, online or offline.

## [0.2.0] — 2026-11-05

### Added
- A Grok Bot tab: the weekly usage bar from the Grok Bot desktop app's sign-in, plus
  an on-demand spend line when the account has a spend limit. It sits beside the Grok
  tab, which still reads the Grok Build CLI; the two are different products with
  different meters. Reading the sign-in needs KWallet. There is no Grok Bot cost
  history yet.
- Existing setups get the new tab without touching Settings. A provider tab you had
  turned off stays off.
- Cost now shows what the tokens went on: uncached input, output, cache reads and
  cache writes, each in tokens and dollars, for Codex, Claude, Gemini, Grok and
  Antigravity. Hover the Today, Last 7 days or Last 30 days line in a tab's cost section
  for that window's split. The cost popout lists it under "By type" for the window the
  Day / Week / Month switch shows. Codex, Gemini and Grok count prompt tokens served
  from cache as cache reads, so their input line is the uncached part only. Antigravity
  reports no cache writes. `backend.py --cost` carries the split as `typeBreakdown`.
- The Claude tab keeps its Session row between sessions. claude.ai sends no 5-hour
  window until your next message, and the row used to disappear; it now reads "Not
  started". The panel icon and tab underline still show the weekly bar meanwhile.
- The Claude Weekly row names where the week's usage went, e.g. "Claude Code 99% ·
  Claude Duet 1%", from claude.ai's own split.
- A Claude bar that claude.ai itself marks as near its limit pulses, even below 72%.
- Right-click the panel icon to refresh, or to unlock KWallet when a tab needs it,
  without opening the popup.

### Changed
- The cost popout's "Top models" list now follows the Day / Week / Month switch: Day
  lists today's models, Week the last 7 days, Month the last 30. It always showed 30
  days before.
- The Grok tab's weekly bar is now read live from xAI's billing service, signed in
  with the `grok` CLI's own sign-in, so it is current between CLI sessions instead
  of only as fresh as the CLI's last start. When that sign-in has expired (the CLI
  renews it, TallyBar does not) or the network is off, the bar falls back to the
  reading in the CLI's log, as before.

### Fixed
- A provider error shown on a tab tooltip is drawn as plain text. Markup in that
  message, including an image link, is no longer fetched when the pointer rests
  on the tab.
- On accounts where Antigravity runs on Google's daily channel, the Antigravity tab
  showed one unlabelled Gemini bar. While the Antigravity desktop app is open, the tab
  now shows Gemini's 5-hour and weekly bars, read from the app. With the app closed it
  shows the 5-hour bar, labelled.
- Claude Code requests made in fast mode now cost twice the standard rate, as
  Anthropic bills them. They were priced as standard requests before. Claude history
  is re-read once after the update.
- When claude.ai rate-limits the widget, it now waits out the server's Retry-After
  (5 minutes when none is given, at most 30) before asking again, and keeps showing the
  last good reading meanwhile. It used to retry on every refresh, which kept the limit
  in place.
- The panel icon now pulses for any usage window near its limit, not just the first
  two. Antigravity's Claude · GPT windows and Claude's per-model weekly caps could
  reach 90% with no warning on the panel.
- Signed-in requests no longer follow a redirect from https to plain http, which
  would have sent non-Secure cookies unencrypted.
- A cost-popout bar's tooltip no longer fails to appear when the pointer moves straight
  from one bar onto the next. It happened most in the Day view, whose bars sit 2 px
  apart: the tooltip stayed hidden until the pointer left the bar and came back.
- Antigravity's newer models (Gemini 4 Argon, Gemini 3.5 Flash Lite, Claude Opus 5.5
  and Sonnet 5.5, and the Gemini 3.8 Flash it runs subagents on) are named and priced
  on a fresh install. They used to show as "Model M…" and bill at Gemini 3.1 Pro rates
  until Antigravity had been open once while TallyBar refreshed. Gemini 4 Argon bills
  at Google's current rate, $2 / $10 per million tokens ($0.10 cached).
- "Cost scan timed out" no longer sticks after an update that changes how logs are
  read. With a large Claude history the first full re-read could take longer than one
  refresh allows, and because none of that work was kept, every refresh started over.
  Progress is now saved as it goes, so the re-read finishes over the next few refreshes.
- The provider chips in Settings no longer run past the right edge of the card.
- Antigravity CLI 1.2 and later: TallyBar can read usage and plan status from a
  running `agy` session again. `agy` now requires a security token on its local API,
  which it shares only with the commands it runs; TallyBar picks it up the first time
  it sees one running and remembers it for that session. No setup needed.
- Antigravity cost was overstated for models newer than TallyBar's built-in list
  (Gemini 3.7 and 3.8 Flash among them): generations read from the conversation
  databases were billed at Gemini 3.1 Pro rates even though the breakdown showed the
  right model. They now bill at the model's own rate (about 31% lower 30-day
  Antigravity cost on a real ledger). Past months already archived keep their
  recorded figures. Without a pricing cache (first run, offline), Gemini 3.5 Flash
  was billed at 3.5 Flash-Lite's rate and 3.6-3.8 Flash at Gemini 3.1 Pro's; the
  built-in table now carries Google's published rates for them.
- Claude Haiku 5.5 is priced correctly. Haiku 5.5 costs five times as much once a
  prompt passes 100,000 tokens, and TallyBar now bills those requests at that rate;
  before, every Haiku 5.5 request used the lower one. Without a pricing cache (first
  run, offline) Haiku 5.5 was billed at Claude Sonnet 4 rates, about 30 times too high.
  Claude Sonnet 4.5 requests over 200,000 tokens now use its long-context rate too.
- Long prompts are now priced at their long-prompt rate for every provider, not only
  Claude: GPT-5.5 and GPT-5.4 past 272,000 tokens, Gemini 2.5 Pro and 3.1 Pro past
  200,000 (Antigravity's Gemini 3.1 Pro included), and Grok 4.x and Grok Build from
  200,000. Each request is priced by its own prompt size. Antigravity CLI sessions known
  only from their status-line total stay at the base rate, since no single request's
  size is recorded. An Antigravity entry that sums several requests is billed at the
  base rate, since no single request's size is known. Antigravity steps rows that
  repeated one request's usage twice are no longer counted twice (entries already
  recorded age out within 35 days). A price list saved by an earlier version is fetched again on the
  next refresh rather than used for up to another day without these rates.
- Without a pricing cache (first run, offline), Gemini 2.5 Pro cache reads are billed at
  $0.125 per million tokens instead of $0.31, and Grok 4.5, 4.3 and 4.20 at the rates
  in LiteLLM's catalog.
- Claude cost on a first run or offline (no pricing cache yet) now uses the right
  rates for Claude Opus 5.5, Opus 5, Sonnet 5.5, Sonnet 5, Fable 5.1 and Mythos 5 / 5.1.
  The built-in price table predated these models, so they were billed at older Sonnet
  rates or the wrong cache-read rate (about 16% too high over 30 days on a real log).
  Online pricing was already correct.
- Claude subagent messages that Claude Code logged without their final token usage
  are no longer counted at a near-zero output figure. Several Claude Code versions do
  this for many subagent turns (among them 2.1.258, 2.1.270 and 2.1.284). Their output
  is now estimated from the visible text and tool input they produced, and hovering
  the cost section says how many output tokens were estimated. Main-session messages
  are unaffected.
- Claude messages logged without a request id are counted once. Some Claude Code
  transcripts carry no request id on any line, so each of their messages was billed
  once per content block (two to three times), and a message repeated from another
  session was billed again (about 2% of 30-day Claude cost on a real log).
- The snapshot's `diagnostics.unpriced_models` names any Claude model in the logs that
  has no price of its own and is billed at the family default rate.
- Antigravity CLI cost was understated: cache reads captured from the CLI's
  conversation databases were collapsed to each conversation's peak instead of
  billed per call, while the same calls captured live were billed in full. Every
  capture path now bills cache reads per call (about a third higher 30-day cost on
  a real CLI-heavy ledger).
- The Claude Code statusline integration now does what its README said: when
  claude.ai can't be read (Cloudflare rate limit, signed out, locked wallet,
  offline), the Claude tab falls back to the quota Claude Code reported to the
  hook instead of showing an error. Previously the capture was written but never read.
- A monthly-budget alert no longer fires a second time after a refresh whose
  cost scan timed out (the missing cost data read as $0 and re-armed the alert).
- During a brief Claude/Gemini/Codex outage the widget keeps showing the last good
  usage bars, but the cost section now updates from this refresh's local logs
  instead of freezing at the cached figures for up to 15 minutes.
- Browser sessions are read from the one browser profile you used most recently,
  and expired cookies are skipped. Previously every profile was merged and the last
  one read (Firefox) won, so a long-abandoned profile could shadow your live
  session — or mix cookies from two Google accounts.
- The custom monthly-budget field reads amounts in your locale: "12,50" in a
  decimal-comma locale is $12.50, not $1250.
- Grok: once the logged billing period has ended (no grok session since), the
  bar reads 0% with the reset projected to the current week instead of repeating
  last week's percentage with "Reset due"; "This week" counts the current week.
- Codex token history no longer counts repeated usage events twice (Codex
  re-emits a turn's usage without new tokens; about 0.2% of tokens on a real log).
- A slow but healthy refresh (e.g. a sluggish claude.ai plus the Codex cookie
  fallback) is no longer abandoned by the widget at 25 s and its result dropped;
  the watchdog now sits above the backend's guaranteed worst case.
- The tray attention badge and the panel's bars and warning pulse ignore
  extra-usage and credit rows (e.g. Claude overage spend), matching the
  notifications, so a nearly-spent overage cap no longer reads as a full usage window.
- Notification text from providers is shown literally: characters like `<` and
  `&` in an error message are escaped instead of being interpreted as markup
  (which could garble the text or turn a link in a response into a live link).
- On a shared machine, Antigravity usage is only read from your own language
  servers — another user's (whose token is visible in the process list) is ignored.
- Claude refreshes make one fewer claude.ai request when the preferred usage
  endpoint isn't available for the account: the miss is remembered for a day
  instead of re-probed every refresh (less Cloudflare rate-limit pressure).

## [0.1.0] — 2026-09-17

First public release.

### Providers
- **Codex** — 5-hour and weekly windows plus plan, from the `codex` CLI's
  app-server over JSON-RPC, with a browser-cookie fallback.
- **Claude** — 5-hour window and both weekly caps, from claude.ai using the
  browser's existing session; plan read from local OAuth credentials.
- **Gemini** — daily usage and the Google One AI credit pool.
- **Antigravity** — Gemini and Claude/GPT quota windows and plan, from the local
  language server and Google's Cloud Code API; token usage harvested from the
  trajectory databases and an incremental RPC watermark.
- **Grok** — xAI's own weekly credit reading, plan and token history from the
  local CLI logs, accumulated into a daily archive so days that scroll out of
  the CLI's rolling log survive.

### Cost
- Pay-per-use cost estimates for every provider, priced from the LiteLLM catalog
  with a disk cache and a built-in fallback table.
- A separate chart window with a 7-day bar chart, month grid, 24-hour histogram
  and a per-model breakdown that expands on click.
- An append-only monthly archive so past months can't be eroded by the rolling
  35-day retention of the Antigravity ledger.
- Local log parsing is cached per file and, for Claude session logs, extended
  from the last complete line rather than reparsed; a snapshot carries
  per-phase timings in `diagnostics.timings`.

### Widget
- Panel display as percentage, cost or bars; per-provider tabs, mute and
  notification thresholds; optional monthly budget alert.
- An elapsed-time marker on every usage bar showing where usage would sit if
  the window were spent evenly.
- Cold start paints the cached snapshot immediately; background refreshes stop
  while the screen is locked.
- Accessible names and roles on interactive controls; user-visible strings
  wrapped for translation.

### Security
- Credentials are scrubbed from every diagnostic string; credentialed Google
  requests refuse redirects; cookie-database copies live in `$XDG_RUNTIME_DIR`
  and are swept; state files and lockfiles are created `0600`.
- Every `Text` element rendering a backend string is pinned to `Text.PlainText`,
  backend-supplied URLs open only when `https`, and `notify-send` arguments are
  `--`-terminated.

[Unreleased]: https://github.com/DLANSAMA/TallyBarPlasmoid/compare/v0.2.1...HEAD
[0.2.1]: https://github.com/DLANSAMA/TallyBarPlasmoid/compare/v0.2.0...v0.2.1
[0.2.0]: https://github.com/DLANSAMA/TallyBarPlasmoid/compare/v0.1.0...v0.2.0
[0.1.0]: https://github.com/DLANSAMA/TallyBarPlasmoid/releases/tag/v0.1.0
