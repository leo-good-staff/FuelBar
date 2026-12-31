<div align="center">

# FuelBar (AIQuotaHUD)

**See how much AI quota you have left and when it resets, right in your Mac menu bar.**

[![GitHub Stars](https://img.shields.io/github/stars/leo-good-staff/FuelBar?style=flat-square&logo=github&label=Stars&color=F59E0B)](https://github.com/leo-good-staff/FuelBar)
[![Latest Release](https://img.shields.io/github/v/release/leo-good-staff/FuelBar?style=flat-square&color=2563EB)](https://github.com/leo-good-staff/FuelBar/releases)
![macOS 14+](https://img.shields.io/badge/macOS-14%2B-111827?style=flat-square&logo=apple&logoColor=white)
![Architecture](https://img.shields.io/badge/Arch-Apple%20Silicon%20%26%20Intel-2563EB?style=flat-square)
![Stack](https://img.shields.io/badge/Stack-SwiftUI%20%2B%20Python%203.11%2B-0EA5E9?style=flat-square)
![Zero Telemetry](https://img.shields.io/badge/Privacy-Zero%20Telemetry-10B981?style=flat-square)
![MCP & Skill](https://img.shields.io/badge/AI%20Native-MCP%20%26%20Skill-8B5CF6?style=flat-square)
![License](https://img.shields.io/badge/License-MIT-64748B?style=flat-square)

**English** | [简体中文](README.zh-CN.md)

[Quick Start](#quick-start) · [Providers](#supported-providers) · [Interface](#interface--customization) · [Accounts](#multi-account-management) · [Polling & Proxy](#polling-settings--local-proxy) · [Plugins](#optional-plugins) · [Toolbox & MCP](#toolbox--ai-native-workflow) · [Architecture](#architecture--extending)

<p align="center">
<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/assets/en/capsule-dark.png">
  <img src="docs/assets/en/capsule-light.png" width="467" alt="Concentric quota rings and a Codex hover card with two accounts">
</picture>
</p>

<p align="center">
<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/assets/en/overview-dark.png">
  <img src="docs/assets/en/overview-light.png" width="570" alt="Overview with a shared Antigravity card and optional AO routing">
</picture>
</p>

<sub>Native macOS heads-up display (HUD) in light and dark mode, shown with sample data. One account switcher controls both Antigravity columns.</sub>

[Star FuelBar on GitHub](https://github.com/leo-good-staff/FuelBar) to help other Mac users find it.

</div>

## Why FuelBar?

| Feature | What You Get |
|---|---|
| Native Mac app | SwiftUI keeps the menu bar widget lightweight without loading Electron. |
| Seven built-in plugins | Compare up to eight channels at a glance. Hover over a ring to see the next reset. |
| Separate accounts | Switch Codex or Antigravity accounts without changing your CLI login. |
| Local storage | Only your user can read and write quota snapshots. FuelBar sends no telemetry. |
| Optional extensions | Track reset announcements, route tasks by quota, add tools or load a language pack. |

## Quick Start

You need macOS 14 or later on Apple silicon or Intel, Xcode Command Line Tools (`xcode-select --install` for `swiftc`) and Python 3.11 or later.
Install Rich for the terminal dashboard (TUI) with `pip install rich`.

### Install FuelBar

For a one-line install in `~/.local/src/fuelbar`, run the following command.

```bash
git clone --depth 1 https://github.com/leo-good-staff/FuelBar.git ~/.local/src/fuelbar && ~/.local/src/fuelbar/install.sh
```

To install in the current directory instead, run each step separately.

```bash
git clone https://github.com/leo-good-staff/FuelBar.git
cd FuelBar
./install.sh
```

The installer sets up the collector (`ai-quota-daemon`), the HUD (`/Applications/AIQuotaHUD.app`) and the TUI (`ai-quota-tui`).
User LaunchAgents start the collector and HUD at login.

### Your First Three Steps

1. **Connect**: Click the menu bar icon to show the HUD. Sign in to the services you use and click refresh.
   Unconfigured channels stay hidden. For WorkBuddy, right-click the icon and choose **Connect WorkBuddy**.
2. **Check your quota**: Click the up arrow to collapse the HUD into a capsule.
   Hover over a ring for details, refresh on the right or click the down arrow to expand.
3. **Make it yours**: Choose **Edit Layout** to arrange cards.
   Open **Polling Settings** from the context menu or Toolbox to change colors, icons and polling intervals.
   Run `ai-quota-tui --once` to see the same readings in Terminal.

### Upgrade

From your existing checkout (use `cd ~/.local/src/fuelbar` for the one-line install), run `git pull --ff-only && ./install.sh`.
Include `--with-mcp` if you use MCP.
Relaunch the HUD, reopen the TUI, restart connected MCP servers and refresh once to load the updated channel definitions.

<details>
<summary>Installer Options and Uninstall Commands</summary>

| Option | What It Does |
|---|---|
| `./install.sh` | Install the collector, HUD and TUI. |
| `--with-mcp` | Add the dependency-free stdio MCP server at `~/.local/bin/ai-quota-mcp`. |
| `--with-skill` | Install the Agent Skill in `~/.agents/skills/mac-ai-quota-widget`. Use `--skill-dir DIR` to choose another location. |
| `--all` | Install the core apps, MCP and Agent Skill. Both plugins below are opt-in. |
| `--with-ao-bridge` | Add the routing bridge, which uses a local model pool configuration. |
| `--with-reset-radar` | Add Reset Radar for reset announcements and countdowns. |
| `--dry-run` | Preview the steps without changing your Mac. |

```bash
# Remove LaunchAgents, AIQuotaHUD.app, MCP and symlinks. Keep local data.
./uninstall.sh

# Also remove configuration and snapshots in ~/.config/ai-quota-hud/
./uninstall.sh --purge-config
```

`--purge-config` only clears that directory. Custom icons, period colors and layout preferences live elsewhere on your Mac.

</details>

## Supported Providers

The collector checks local logins and command-line tools (CLIs).
Seven plugins cover eight channels because Antigravity reports Gemini and Claude separately on one card.
The available windows depend on each service.

| Provider | How FuelBar Connects | Quota and Reset Information |
|---|---|---|
| Codex | `~/.codex/auth.json` | Usually 5h and weekly, sometimes daily or monthly |
| Claude Code | Existing Claude.ai Pro, Max or Team OAuth login in Claude Code | Native Anthropic 5h and weekly (`7d`) quota |
| Antigravity | `agy` via `$AGY_BIN`, `PATH` or `~/.local/bin/agy` | Separate 5h and weekly readings for Gemini and Claude |
| Kimi | `~/.kimi/credentials/kimi-code.json` with automatic token renewal | Shared monthly total, weekly, daily and 5h balances with reset times |
| Alibaba Bailian (Token Plan) | `bl` via `$BL_BIN`, `PATH` or `~/.local/bin/bl` | Monthly, weekly and 5h percentages, plus credits when available |
| MiniMax | `$MINIMAX_CODING_API_KEY`, `~/.config/ai-quota-hud/minimax.json` or `~/.kimi/config.toml` | Weekly and 5h quota with reset times |
| WorkBuddy | Built-in WKWebView sign-in from the menu bar or Toolbox | Remaining and total monthly credits, plus the reset date |

- **Claude Code**: The native `claude-code` card appears only for a detected account.
  FuelBar reads the login without renewing or rewriting credentials. If you see **Relogin**, sign in again in Claude Code.
  Reset Radar sends `@ClaudeDevs` notices only to this card. Antigravity’s `agy-claude` quota is independent.
- **Antigravity**: For a registered default login or an isolated account with a token file, a transient `auth_blocked` triggers one brief wait and retry within the remaining timeout.
  If it persists, the card shows **Relogin**.
  Only a sanitized reason (`browser_blocked` or `cli_keyword:<keyword>`) goes into `daemon.log`.
- **WorkBuddy**: The **Sync** button waits up to `15s` for a background refresh to release the lock. If it stays busy, try again later.
  Even after repeated conflicts, a failed verification can restore the last verified session, provided no other login has replaced the pending one.

<details>
<summary>How Kimi and Kimi Code Share a Monthly Limit</summary>

FuelBar calculates the remaining percentage as `(1 - used_ratio) × 100%` from `usages.limit_month_total` in `/coding/v1/usages`.
Only that entry’s `reset_time` sets the monthly reset. A missing or invalid time stays blank.
The total includes `limit_month_code`, so the breakdown never counts twice or competes for the lowest reading.

If the total is invalid or only the Code breakdown is present, other valid windows stay visible.
No previous monthly reading or web coding quota fills the gap.
If both fields are absent, a legacy monthly window from the same response still works.
A failed request preserves the old timestamp and flags the error.

Matching weekly and 5h reset times cannot identify an account.
FuelBar leaves `kimi-monthly-source.json` and its target files untouched and no longer reads them.
If you relied on those files, the monthly gauge returns when the API supplies a valid monthly window.

</details>

## Interface & Customization

### Reading the Rings

Start with the caption under each ring.
If Codex has 76% left this month, 38% this week and 92% in the five-hour window, you’ll see **W 38%** and the weekly reset time.
The lowest percentage wins. Ties follow declaration order. Missing reset times stay blank.

- **Periods**: Each expanded card has one gauge per window.
  On the capsule, arcs and labels use purple for monthly (`M`), blue for weekly (`W`), teal for daily (`D`), pink for hours (`5h`) and gray for other periods.
- **Ring order**: Known windows (`month`, `week`, `day`, `<N>h`) run from longest outside to shortest inside.
  Custom windows keep their declared positions.
  Up to three rings appear per channel, with priority given to month, week and the lowest reading.
- **Warnings**: Percentage text, hover dots and the `+N` count use green at 50% or above, orange from 20% to below 50% and red for positive readings below 20%.
  Period colors never change these thresholds or colors.
- **Empty readings**: An empty track means `0%`. A dashed track with `—` means no data. Positive readings below 0.1% appear as `<0.1%`.
- **Hover details**: See all periods, percentages, warning dots, local reset times (`MM-dd HH:mm`), available credits, stale readings and alerts.
  Period labels here stay gray unless customized. Colors update even while the pointer stays still.
- **Overflow**: The capsule follows your saved card order.
  Above seven channels, it shows the first six and a `+N` slot colored by the lowest hidden reading.
  Hover there for each hidden channel’s lowest percentage and reset time.
- **Refresh**: The capsule stays collapsed. The button spins and ignores clicks until all channels finish.
  If you paused automatic polling, it stays paused.

### Period Colors, Layout & Icons

Open **Polling Settings** to scale the capsule from 80% to 250% (default 115%). Screen width limits the maximum.

<p align="center">
<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/assets/en/settings-dark.png">
  <img src="docs/assets/en/settings-light.png" width="464" alt="Polling lanes, capsule size and period colors">
</picture>
</p>

- **Period Colors**: Set global colors for any declared period, including custom ones. Scroll when there are more than four.
  In **Channel Overrides** (`X/Y changed`), you can even set different colors for Gemini and Claude.
  Channel colors take precedence over global choices, then adaptive defaults.
- **Restore colors**: Undo one period, choose **Reset Channel** or use **Reset All** to clear the palette and restore editing if the file is damaged.
  Changes apply immediately without **Save Settings**.
  FuelBar atomically replaces `~/Library/Application Support/AIQuotaHUD/period-colors.json` (directory `0700`, file `0600`) independently of polling settings.
- **Edit Layout**: Choose two or three columns. Name a **New Group** and drag cards between groups using the blue insertion line.
  **Done** saves locally, **Undo** reverses one step and **Cancel** discards edits. Narrow screens temporarily use two columns.
- **Icons**: In **Polling Settings → Providers**, click an icon and select a local PNG or JPEG up to 5 MiB and 4096 pixels on its longest side.
  Changes apply immediately on this Mac. Gemini and Claude have separate icons. Undo restores the selected channel’s plugin icon.

### Hot-Pluggable Language Packs

Right-click the HUD and choose **Language**, or press `s` then `g` in the TUI.
Both follow the system by default and share `~/.config/ai-quota-hud/ui-preferences.json`.
A valid `AI_QUOTA_LANG` takes priority for one process, as in `AI_QUOTA_LANG=en ai-quota-tui`.

<p align="center">
<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/assets/en/languages-dark.png">
  <img src="docs/assets/en/languages-light.png" width="1100" alt="The same snapshot in English and Simplified Chinese">
</picture>
</p>

To try Japanese, back up any existing `ja.json` before running this example.

```bash
mkdir -p ~/.config/ai-quota-hud/locales
cat > ~/.config/ai-quota-hud/locales/ja.json <<'JSON'
{"version": 1, "code": "ja", "display_name": "日本語", "match_prefixes": ["ja"], "fallback": "en", "messages": {"当前显示": "表示中", "当前显示  {0}": "表示中  {0}"}}
JSON
```

Select **日本語**. “Showing” becomes “表示中”, `{0}` keeps the account label and the untranslated “Show in HUD” falls back to English.
Add, edit or remove packs without rebuilding or restarting either app.

## Multi-Account Management

FuelBar stores Codex and Antigravity OAuth profiles in separate directories and checks each account independently.
Switching changes the quota shown in the capsule and overview. Your CLI default login stays the same. No routing plugin is required.

<p align="center">
<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/assets/en/accounts-dark.png">
  <img src="docs/assets/en/accounts-light.png" width="472" alt="Two isolated Codex accounts and browser or terminal sign-in options">
</picture>
</p>

1. **Sign in**: Open **Accounts → + Sign In** and choose **Sign In via Browser** or **Sign In via Terminal**.
   Advanced import accepts an existing configuration directory.
2. **Switch in the HUD**: **Showing** marks the current account.
   Choose **Show in HUD** on another row or use the hover arrows (`‹ 1/2 ›`).
3. **Switch in the TUI**: Look for the readable account prefix. Press `,` or `.` for the first switchable channel.
   For another channel, press `a`, choose it with `[` or `]`, then select an account with the arrow keys and press `Enter`.

## Polling Settings & Local Proxy

The collector rereads `~/.config/ai-quota-hud/daemon-config.json` between polls.
Changes to lanes (`polling_lanes`), provider assignments (`provider_lanes`), `proxy`, timeouts and retries take effect without restarting a LaunchAgent.

### Per-Provider Local Proxy Guard

Each provider has a separate switch and port. With the guard off (default), polling follows system network settings.
Turn it on to use HTTP `CONNECT` through `127.0.0.1:<port>`. FuelBar sets the same proxy for CLI probes.

**If the port is unreachable, FuelBar skips affected providers and keeps their last readings.
It never retries directly.** Providers on other ports keep refreshing.

- **HUD**: Right-click the menu bar icon and open **Polling Settings → Providers → Local Proxy**. Dividers separate providers.
  Enter a port or click **Read System Proxy** to copy the local macOS HTTP or HTTPS port into the draft without changing any switches.
  Enable the provider and click **Save Settings**. Enabled switches stay bright blue even when the HUD loses focus.
- **TUI**: Press `s` and select the provider’s proxy row. Type a port or press `p` to read it from macOS.
  Press `Enter` to save, then `Space` or `l` to toggle the guard. Moving away or exiting discards an unconfirmed port.
- **File**: Merge the following entry into `daemon-config.json`, preserving other settings. Ports are integers from 1 to 65535.
  An omitted port defaults to `7890`.

```json
{
  "proxy": {"codex": {"enabled": true, "port": 7892}}
}
```

If your proxy maps ports to regional exit IPs, you could use `7892` for Codex and `7893` for `claude-code`.
All accounts and channels of one provider share a port, including both Antigravity channels.
Reset Radar uses no account credentials and has no proxy switch.

### Custom Polling Lanes & Budgets

| Provider | Default Lane | Interval | Timeout | Retries |
|---|---|---|---|---|
| Antigravity | `slow` | 10 min (600s) | 75s | 1 |
| Codex | `fast` | 5 min (300s) | 30s | 1 |
| Bailian | `fast` | 5 min (300s) | 30s | 0 |
| Other built-ins | `fast` | 5 min (300s) | 15s | 0 |

Set intervals to 1–120 minutes (60–7200s), timeouts to 5–180s and retries to 0–3.
The HUD allows `90s–360s` for a manual refresh, calculated as `clamp(max(timeout × (retries + 1)) + 30s, 90s, 360s)`.

- **Manage lanes**: In **Polling Settings**, click **+ Add Lane**.
  Use the pencil to rename a lane (1–24 printable characters) or choose a preset (1, 5, 10, 20 or 60 minutes).
  Fine-tune with `−` and `+`.
- **Delete a lane**: Unused lanes disappear immediately from the draft. For an occupied lane, choose **Move to** and confirm deletion.
  Keep at least one lane.
- **Assign providers**: Under **Providers**, choose a **Lane** and click **Save Settings**.
  Each `provider_id` maps to one `lane.id`, so Gemini and Claude share Antigravity’s schedule.
  **Restore Defaults** stages the original two lanes and turns off all proxy guards when saved.
- **TUI**: Press `s` to edit intervals, timeouts and retries. On a lane row, `l` or `Space` cycles existing lanes.
  Use the HUD to create, rename or delete lanes.
- **CLI**: `config get` shows the effective settings, file path and lane IDs.
  Use `--lane PROVIDER=LANE_ID` with a plugin ID or an alias (`agy`, `bailian`, `codebuddy`, `kimi-code`).
  Use `--fast-interval` or `--slow-interval` only with the corresponding `fast` or `slow` lane.

```bash
ai-quota-daemon config get
ai-quota-daemon config set --fast-interval 240 --slow-interval 600 \
    --timeout antigravity=50 --retry kimi=2 --lane bailian=slow
```

Use `ai-quota-daemon config reset` to restore default lanes and disable all proxy guards.

`ai-quota-daemon refresh-now --lock-timeout SEC` accepts `0..30` seconds for acquiring the refresh lock.
The CLI defaults to `0` (return immediately if busy).
To match the WorkBuddy HUD action, run `ai-quota-daemon refresh-now --provider workbuddy --lock-timeout 15 --json`.

All three editors share `daemon-config.json.lock`, preserve unknown keys and refuse to overwrite corrupt JSON. Writes are atomic.
The collector emits `fast_interval_sec` and `slow_interval_sec` when those lanes exist.

## Optional Plugins

### Reset Radar & 24h Pre-Reset Surge

Install with `./install.sh --with-reset-radar`.
If FuelBar is already running, use `./plugins/reset-radar/install.sh` from the repository root to add just the plugin.
The HUD and TUI pick it up without restarting.

- **Regular resets**: Look below an expanded gauge or beside the TUI percentage for countdowns like `2d14h` or `42m`.
  An unused five-hour window shows **Ready**.
- **Announcements**: In the final 24 hours, the ⚡ countdown in the card header uses `scheduledAt` or, if unavailable, `estimatedWindowEnd`.
  A full reset at or after publication (`latestResetAt >= publishedAt`) clears the notice.
  A `banked` card shows only the redemption deadline and never triggers a surge.
- **Data sources**: Radar reads public announcements from `reset-tracker.com/api/v1/status.json`, `reset-tracker.com/feed.xml` and `theresetwars.com/api/resets.json`.
  It writes `~/.config/ai-quota-hud/reset-radar.json` with permissions `0600`.
- **Fallback**: After 15 minutes without updates, normal display and routing resume.
  Run `./plugins/reset-radar/install.sh --uninstall` to remove the plugin and its files without restarting.

With pacing enabled in the [routing bridge](#ao-multi-role-routing-bridge), eligible accounts get priority for new tasks in the last 24 hours before a weekly, monthly or announced full reset.
A daily or five-hour reset alone cannot trigger a surge.

Overall quota, the relevant weekly or monthly balance and any [rolling weekly budget](#monthly-only-plans) must each have more than 5% left.
A five-hour window must have at least 20% left if present.

The bridge chooses an available flagship model authorized for that account, or keeps the current model if none qualifies.
Either way, it selects the highest supported reasoning effort.

### AO Multi-Role Routing Bridge

Install with `./install.sh --with-ao-bridge` to connect Agent Orchestrator (AO) to your local model pools.
**Worker**, **Researcher**, **Planner** and **Reviewer** each have a pool.
Researcher has its own selection of top-tier reasoning models.

<p align="center">
<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/assets/en/routing-dark.png">
  <img src="docs/assets/en/routing-light.png" width="400" alt="Four role pools, two GPT Pro accounts and an exhausted weekly budget">
</picture>
</p>

- **Read a candidate**: The first line shows model, reasoning effort, the `fast` flag when enabled and live score.
  The second shows a color icon, readable account prefix and remaining quota.
  For a single automatic account, the HUD can show the provider name in place of a raw identifier.
  Aliases, organizations, explicit bindings and multi-account labels remain visible.
- **Compare accounts**: One automatic entry can yield several eligible candidates for the same model, like the two separately scored GPT Pro rows above.
  D’Hondt rotation factors in recent assignments and active jobs, choosing a provider and account first, then a model.
- **Link accounts**: Pair an execution account with a quota account using [`ao-pool.py accounts link` or `accounts unlink`](plugins/ao-bridge/README.md).
  The bridge verifies both sides and enforces one-to-one links.
  An unpaired default account can still show a real anonymous single-account reading without being marked as paired.

#### Monthly-Only Plans

With pacing and provider protection enabled, AO tracks spending against the full month, a rolling week (25% of monthly quota) and a short window (8%) for plans without weekly limits, such as WorkBuddy and some Bailian Token Plans.
This works without [Reset Radar](#reset-radar--24h-pre-reset-surge).

At 5% or less of the short budget, AO prefers other accounts but can fall back if all candidates are low.
An empty weekly budget rules out fallback.
That’s why the screenshot shows WorkBuddy as `exhausted` with 67% of its monthly credits left.

#### Refresh the Catalog and Save a Pool

In the HUD, open routing details and choose **Configure Pools**.
In the TUI, press `/` to cycle pools, `m` to edit and `[` or `]` to change roles.

- **Browse models**: `GET /v1/pools` loads catalogs in the background. You can use existing models while waiting.
  For `codebuddy-cli`, the bridge queries the local CLI with an `8s` timeout and caches successful results for `300s`.
- **Refresh Catalog**: Click to update the lists for enabled channels. Your unsaved draft stays intact.
  Refreshing leaves third-party CLI settings and the pool file untouched. This requires `POST /v1/pools/refresh-catalog`.
  With the bundled bridge, the HUD reports that manual refresh is unavailable. Background discovery still works.
- **Save**: The HUD and TUI allow `25s` for `POST /v1/pools/update`. Saving stops if the preview cannot be verified.
  The editor distinguishes a configuration mismatch from a preview error (`rotation.error`), a stale or missing snapshot (`snapshot_stale`, `snapshot_unavailable`) or a request timeout.
- **Check before retrying**: After `503 POOL_REFRESH_TIMEOUT`, reopen the pool.
  The write may have succeeded even though the preview timed out.

The bridge caches `GET /v1/snapshot` previews.
It records timestamps after each build and skips writes when the content and generation match.
This avoids rebuild loops while still picking up external changes to `account-links.json` immediately.

## Toolbox & AI-Native Workflow

- **Native tools**: Use `native` for WorkBuddy sign-in, Polling Settings and two-factor authentication (2FA).
  Import a QR code or secret to generate time-based one-time passwords (TOTP).
- **Web pages**: Embed a page using `web_url` with optional health checks (`healthUrl`) and automatic startup (`startCmd`).
- **Local web apps**: Run a local `web_bundle` of HTML and JavaScript under `aihud-bundle://` with theme and clipboard access through `window.AIHUD`.
- **Command cards**: A `command` tool turns a script’s `CommandCardPayload` JSON into native metrics, progress bars, badges and buttons.

### Add Tools with MCP and the Agent Skill

Run `./install.sh --with-mcp --with-skill` to install the Model Context Protocol (MCP) server and Agent Skill.
The server exposes eight tools.

| Task | Tools |
|---|---|
| Check or refresh quota | `quota_status`, `quota_refresh` |
| List, scaffold and test tools | `toolbox_list`, `toolbox_scaffold`, `toolbox_validate` |
| Manage tools | `toolbox_add`, `toolbox_update`, `toolbox_remove` |

Try asking your assistant to build a Docker container status card, validate it and add it to the Toolbox.

<details>
<summary>MCP Client Configuration</summary>

Install the server with `./install.sh --with-mcp` or `bash mcp/install.sh`.
If your client does not expand `~`, use the absolute path printed by the installer.

**Claude Desktop / Cursor (JSON)**

```json
{
  "mcpServers": {
    "ai-quota": {
      "command": "~/.local/bin/ai-quota-mcp"
    }
  }
}
```

**Claude Code (CLI)**

```bash
claude mcp add --transport stdio ai-quota -- ~/.local/bin/ai-quota-mcp
```

**Codex (`~/.codex/config.toml`)**

```toml
[mcp_servers.ai-quota]
command = "$HOME/.local/bin/ai-quota-mcp" # Replace with the absolute path printed by bash mcp/install.sh
```

</details>

## Architecture & Extending

The collector pauses automatic polling while the screen is locked. If a probe fails, it can retain the last reading and mark it stale.
The SwiftUI HUD, Rich TUI and MCP server read the same local snapshot.
When the bridge is online, the overview can show a routing card without using a capsule slot.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/assets/en/architecture-dark.png">
  <source media="(prefers-color-scheme: light)" srcset="docs/assets/en/architecture-light.png">
  <img src="docs/assets/en/architecture-light.png" alt="FuelBar collects quota through seven built-in plugins and an optional per-provider proxy guard. The HUD, terminal and MCP server share one local snapshot. Reset Radar and the routing bridge are optional.">
</picture>

### Add a Provider

Place a reviewed Python module directly in the [providers package](daemon/ai_quota_daemon/providers/).
The collector discovers it at startup. Install only trusted code because plugins run with the collector’s permissions.

Declare each channel’s name, ordered windows and default icon. The collector writes these into `provider_registry` in the snapshot.
The HUD and TUI use these definitions, and MCP recognizes custom windows.
With current clients, restart the collector and refresh after adding a module. No HUD rebuild is needed.

A plugin must explicitly accept and use `proxy_route` to work with the [local proxy guard](#per-provider-local-proxy-guard).
When the guard is on, the collector skips older plugins without that parameter and retains their previous readings.

### Extension Guides

| Guide | Topics |
|---|---|
| [Reset Radar](plugins/reset-radar/README.md) | Announcement sources, countdowns and surge eligibility |
| [AO Bridge](plugins/ao-bridge/README.md) | Pools, account rotation and pacing previews |
| [MCP Server](mcp/README.md) | Dependency-free JSON-RPC 2.0 server built on the Python standard library |
| [Agent Skill](skills/mac-ai-quota-widget/SKILL.md) · [Tool Development](skills/mac-ai-quota-widget/references/tool-development.md) | `CommandCardPayload`, `window.AIHUD` and templates |
| [Contributing](CONTRIBUTING.md) · [Two-Channel Example](daemon/tests/fixtures/orbit.py) · [Developer Index](docs/README.md) | Add providers, optional plugins and Toolbox templates |

## Keyboard Shortcuts

<details>
<summary>Menu Bar and Terminal Controls</summary>

Click the menu bar icon to toggle the HUD. It remembers visibility and position.
Right-click the icon or a card to stream parallel updates, pause or resume polling, open Toolbox, 2FA or Polling Settings, connect WorkBuddy, launch the TUI, snap below the menu bar or switch between desktop and always-on-top modes.

| TUI Context | Controls |
|---|---|
| Start | `ai-quota-tui` opens the live view. Use `--once` for one frame or `--compact` for a smaller view. |
| Dashboard | `r` reloads the snapshot, `R` probes all providers, `p` pauses or resumes polling, `v` changes view and `q` or `Esc` quits. |
| Accounts and routing | `,` / `.` switch accounts and `a` opens account details. With the bridge active, `Tab` / `[` / `]` switch panels or pools, `/` cycles roles and `m` opens the editor. |
| Settings | `s` opens settings, `g` cycles languages. Select with `↑` / `↓` or `j` / `k`, adjust with `-` / `+` or `[` / `]`. Return with `s` or `Esc`. |
| Settings rows | `l` or `Space` cycles lanes or toggles the proxy. `r` restores defaults. `0` types a digit on proxy rows and restores defaults elsewhere. |

</details>

## Privacy & Security

- **Network**: Quota checks contact providers. Optional plugins, web pages and scripts can also use the network.
  FuelBar sends no telemetry.
- **Storage**: FuelBar writes snapshots, polling settings and sessions atomically under `~/.config/ai-quota-hud/` (directory `0700`, files `0600`).
- **Keychain**: TOTP secrets stay in macOS Keychain with an in-memory session cache to reduce prompts.
- **Isolation**: Error logs redact credentials.
  Local `web_bundle` pages can only access files within their bundle root via `aihud-bundle://`.

## Support & License

[Open an issue](https://github.com/leo-good-staff/FuelBar/issues/new) with the provider and quota windows you’d like to see, or contribute a [language pack](#hot-pluggable-language-packs) as `locales/<code>.json`.

The HUD and menu bar context menus, Toolbox and TUI (`s` then uppercase `G`) open the [GitHub repository](https://github.com/leo-good-staff/FuelBar).
Only you can click **Star**.

FuelBar is available under the [MIT License](LICENSE).
