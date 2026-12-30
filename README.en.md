<div align="center">

# FuelBar (AIQuotaHUD)

**FuelBar is a native Mac app that puts an AI quota fuel gauge in the menu bar, with optional Reset Radar and routing that paces usage across models.**

[![GitHub Stars](https://img.shields.io/github/stars/leo-good-staff/FuelBar?style=flat-square&logo=github&label=Stars&color=F59E0B)](https://github.com/leo-good-staff/FuelBar)
[![Latest Release](https://img.shields.io/github/v/release/leo-good-staff/FuelBar?style=flat-square&color=2563EB)](https://github.com/leo-good-staff/FuelBar/releases)
![macOS 14+](https://img.shields.io/badge/macOS-14%2B-111827?style=flat-square&logo=apple&logoColor=white)
![Architecture](https://img.shields.io/badge/Arch-Apple%20Silicon%20%26%20Intel-2563EB?style=flat-square)
![Stack](https://img.shields.io/badge/Stack-SwiftUI%20%2B%20Python%203.11%2B-0EA5E9?style=flat-square)
![Zero Telemetry](https://img.shields.io/badge/Privacy-Zero%20Telemetry-10B981?style=flat-square)
![MCP & Skill](https://img.shields.io/badge/AI%20Native-MCP%20%26%20Skill-8B5CF6?style=flat-square)
![License](https://img.shields.io/badge/License-MIT-64748B?style=flat-square)

**English** | [简体中文](README.zh-CN.md)

[Quick start](#quick-start) · [Reset Radar](#hot-pluggable-reset-radar--24h-pre-reset-surge) · [Reading the rings](#reading-the-rings) · [Languages](#hot-pluggable-language-packs) · [Period colors](#period-colors) · [Polling lanes](#custom-polling-lanes) · [Layout & icons](#layout-and-icons) · [Providers](#supported-providers) · [Local proxy](#per-provider-local-proxy-guard) · [Multi-account & bridge updates](#multi-account--reliability-updates) · [Toolbox & MCP](#extensible-toolbox-and-ai-native-workflow) · [Architecture](#architecture--plugin-ecosystem) · [Shortcuts](#keyboard-shortcuts)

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

<sub>Both themes use the native heads-up display (HUD) and synthetic data. Gemini and Claude share one Antigravity card with a single account switcher.</sub>

If FuelBar helps you avoid surprise 5-hour or weekly limits, please consider [giving it a ★ on GitHub](https://github.com/leo-good-staff/FuelBar) so other Mac developers can find it.

</div>

## Why FuelBar?

| Feature | What you get |
|---|---|
| Native macOS HUD | SwiftUI keeps the menu bar widget lightweight by avoiding the memory overhead of an Electron runtime. |
| Seven built-in providers | Concentric rings show quota for Codex, Claude Code, Antigravity, Kimi, Bailian, MiniMax and WorkBuddy. Hover to see when each limit resets. |
| Separate logins | Codex and Antigravity keep OAuth profiles in separate directories. Switching the displayed account leaves your CLI login unchanged. |
| Local storage | Quota snapshots stay on your Mac in owner-only files (`0600`). The app sends no telemetry. |
| Extensions | Add tools with the optional zero-dependency Model Context Protocol (MCP) server and Agent Skill. Load JSON language packs without restarting. |

## Quick Start

> Requires macOS 14+, Xcode Command Line Tools (`xcode-select --install` for `swiftc`), Python `>= 3.11` (`rich` is required for `ai-quota-tui`, e.g. `pip install rich`).

For a first install in `~/.local/src`, run this one line.

```bash
git clone --depth 1 https://github.com/leo-good-staff/FuelBar.git ~/.local/src/fuelbar && ~/.local/src/fuelbar/install.sh
```

Or clone into the current directory and install step by step.

```bash
git clone https://github.com/leo-good-staff/FuelBar.git && cd FuelBar
./install.sh
```

The installer sets up the collector (`ai-quota-daemon`), the native HUD (`/Applications/AIQuotaHUD.app`) and the terminal dashboard (`ai-quota-tui`). User LaunchAgents start the collector and HUD at login.

1. **Click the menu bar icon** to show or hide the HUD. Sign in to your providers, then click refresh. Unconfigured channels stay hidden. Right-click the icon to connect WorkBuddy.
2. **Click the up arrow** at the top right to collapse the HUD into the concentric-ring capsule. Hover over a ring for details, click the refresh button to update all channels in place, or click the down arrow to expand.
3. **Choose Edit Layout** to arrange cards. Open **Polling Settings** from the right-click menu or Toolbox to customize period colors, channel icons, and custom polling lanes. Run `ai-quota-tui --once` to see the same local snapshot in your terminal.

**Updating?** Open your existing checkout (`cd ~/.local/src/fuelbar` for the one-line install above). Older checkouts can keep their original directory. Run `git pull --ff-only && ./install.sh`. Add `--with-mcp` if you use MCP. Reopen the terminal dashboard, restart any connected MCP server and refresh once to load the new channel definitions.

<details>
<summary>Installer options and uninstall commands</summary>

| Flag | Description |
|---|---|
| `./install.sh` | Core suite only (`daemon` + `HUD` + `TUI`) |
| `--with-mcp` | Also install the zero-dependency stdio MCP server (`~/.local/bin/ai-quota-mcp`) |
| `--with-skill` | Install the Agent Skill to `~/.agents/skills/mac-ai-quota-widget` (override with `--skill-dir`) |
| `--all` | Install core suite + MCP + Agent Skill |
| `--with-ao-bridge` | Install optional multi-role model routing bridge (requires local pool config) |
| `--with-reset-radar` | Install the optional [Reset Radar](plugins/reset-radar/README.md) plugin (excluded from `--all`). |
| `--dry-run` | Preview planned steps without modifying the system |

```bash
# Remove LaunchAgents, AIQuotaHUD.app, MCP, and symlinks (preserves ~/.config/ai-quota-hud/)
./uninstall.sh

# Also remove configuration and local snapshots in ~/.config/ai-quota-hud/
./uninstall.sh --purge-config
```

The additional cleanup by `--purge-config` is limited to the directory above. Custom icons, period colors, and layout preferences are stored separately on this Mac.

</details>

## Hot-Pluggable Reset Radar & 24h Pre-Reset Surge

Run `./install.sh --with-reset-radar` for a new install.
If FuelBar is already running, use `./plugins/reset-radar/install.sh` from the repository root to add just the plugin.
The HUD and terminal pick it up without a restart.

**Where to look**

- Expand the HUD to see countdowns such as `2d14h` or `42m` under each gauge with a known reset time. In `ai-quota-tui`, look to the right of the remaining percentage. An unused five-hour window shows `Ready`.
- Look for a `⚡` countdown in the card header when a reset is announced. A `banked` reset card only shows the redemption deadline and never triggers a surge.

Reset Radar reads official reset announcements from `reset-tracker.com/api/v1/status.json`, `reset-tracker.com/feed.xml` and `theresetwars.com/api/resets.json`.

The plugin writes `~/.config/ai-quota-hud/reset-radar.json` by default with owner-only permissions (`0600`). If updates stop for 15 minutes, the usual reset times and routing return automatically.
Run `./plugins/reset-radar/install.sh --uninstall` to stop the plugin, remove its files and restore the usual display and routing without restarting.

**How the 24h surge works**

With pacing enabled in the optional [Agent Orchestrator (AO) bridge](plugins/ao-bridge/README.md), AO routes new tasks to eligible accounts first when a weekly or monthly reset is at most 24 hours away.
Daily and five-hour resets alone never trigger a surge.

For a reset notice, the countdown uses the scheduled time (`scheduledAt`) or, if unavailable, the end of the estimated window (`estimatedWindowEnd`). In the final 24 hours before either reset time, the HUD shows a `⚡` countdown and AO can boost eligible accounts.
When a full reset occurs at or after the notice was published (`latestResetAt >= publishedAt`), Reset Radar automatically clears that notice to prevent a surge from using fresh quota.

- Overall quota, the applicable weekly or monthly quota and any calculated weekly budget must each have `>5%` left. If there’s a `5h` window, it must have at least `20%` left.
- AO selects an available flagship model authorized for the same account and uses its highest supported reasoning effort. If no flagship qualifies, AO uses the current model at its highest supported effort.

**Pacing monthly-only plans**

Even without Reset Radar, AO can slow down early spending on plans without a native weekly window, such as Bailian Token Plan and WorkBuddy.
With provider protection on, AO checks spending against three budgets. It tracks the full month, a rolling week (`25%` of the monthly quota) and a shorter window (`8%`).
When the short-term budget has `5%` or less left, AO prefers other accounts. If all candidates are low, AO can still use the account unless its weekly budget is exhausted.

## Hot-Pluggable Language Packs

Right-click the HUD and choose **Language**, or press `[s] -> [g]` in the terminal dashboard to cycle languages. Both interfaces share `~/.config/ai-quota-hud/ui-preferences.json` and follow the system by default. A valid `AI_QUOTA_LANG` override such as `AI_QUOTA_LANG=en ai-quota-tui` takes priority for that process.

To add Japanese, save this minimal pack as `ja.json`. Back up any existing file with that name first.

```bash
mkdir -p ~/.config/ai-quota-hud/locales
cat > ~/.config/ai-quota-hud/locales/ja.json <<'JSON'
{"version": 1, "code": "ja", "display_name": "日本語", "match_prefixes": ["ja"], "fallback": "en", "messages": {"当前显示": "表示中", "当前显示  {0}": "表示中  {0}"}}
JSON
```

Select **日本語**. “Showing” becomes “表示中”. The `{0}` slot keeps the account label, and “Show in HUD” comes from the English fallback. Add, edit or remove a JSON pack while the apps are running. No rebuild or restart is needed for pack changes. After upgrading the programs themselves, relaunch the HUD and reopen the terminal dashboard once.

<p align="center">
<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/assets/en/languages-dark.png">
  <img src="docs/assets/en/languages-light.png" width="1100" alt="The same snapshot in English and Simplified Chinese">
</picture>
</p>

## Reading the rings

Set the capsule scale in **Polling Settings**. It starts at **80%**, defaults to **115%** and tops out at **250%** when the screen is wide enough. Hover over Codex and use `‹ 1/2 ›` to switch the account shown on both the capsule and the overview.

The capsule stacks up to three rings per channel. The expanded cards show one gauge per period. Compact labels `M / W / D / 5h` mean monthly, weekly, daily and five-hour windows.

- **Concentric arcs and period labels** use the **period color** so you can tell windows apart at a glance: built-in adaptive defaults are purple for monthly, blue for weekly, teal for daily, magenta/pink for hour windows (`5h`, etc.), and neutral gray for other custom periods.
- **Percentage warning colors** apply separately to the **percentage text** under each ring and the **status dots** in the hover card (plus the `+N` overflow count): green at `50%` or above, orange from `20%` to below `50%`, and red for positive values below `20%`. Customizing period colors never alters warning thresholds or warning colors.
- **Ring order and the 3-ring cap.** Known windows (`month`, `week`, `day`, `<N>h`) sort from longest on the outside to shortest on the inside; custom periods keep their declared positions. If a channel has more than three periods, up to three appear on the rings—prioritizing `month`, `week`, and the lowest remaining period—while hovering always shows the full list.
- **Read the lowest window first.** Codex has 76% monthly, 38% weekly and 92% over five hours. The caption shows `W 38%` and the weekly reset time. Ties follow declaration order. Missing reset times stay blank.
- **Zero and missing readings.** An empty track means `0%`. A dashed track with `—` means no reading. Positive values below 0.1% show as `<0.1%`.
- **Up to seven slots and `+N` overflow.** Slots follow your saved card order. With more than seven channels, the first six keep their concentric rings and the last slot shows `+N`, colored by the lowest remaining warning threshold across the hidden channels. Hover over `+N` to list each hidden channel’s lowest quota and reset time.
- **Refresh in place.** Click the refresh button on the right to update all channels without expanding. The button spins and ignores further clicks until the refresh finishes. If automatic polling is paused, a manual refresh leaves it paused.

### Period colors

Open **Polling Settings → Period Colors** to customize ring and label colors globally or override them for individual channels. Changes are stored locally in `~/Library/Application Support/AIQuotaHUD/period-colors.json` (`0700` dir / `0600` file, atomic replace), take effect **immediately** without clicking **Save Settings**, and remain completely independent of polling configuration (`daemon-config.json`).

<p align="center">
<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/assets/en/settings-dark.png">
  <img src="docs/assets/en/settings-light.png" width="464" alt="Polling lanes, capsule size and period colors">
</picture>
</p>

- **Global defaults.** Pick a color for any declared period across installed providers (Monthly, Weekly, Daily, 5h, or custom plugin periods; scrolls when more than four exist).
- **Per-channel overrides.** Expand **Channel Overrides** (`X/Y changed`) to override individual channels independently—including separating Gemini and Claude under Antigravity. Precedence is **channel override → global custom color → built-in adaptive default**.
- **Reset controls.** Each customized period has an undo button; each modified channel offers **Reset Channel**; **Reset All** clears every override (and also unlocks editing if the palette file is damaged).
- **Hover details.** Hovering any ring shows every declared period, its remaining %, warning dot, local `MM-dd HH:mm` reset time when valid, credits when available, stale state, and alert details. Customized period colors tint their period labels in the hover card (default uncustomized labels stay neutral gray) and update live even while the pointer stays still.

## Layout and icons

Choose **Edit Layout** and select two or three columns. Use **New Group** to name a group, then drag cards to the blue insertion line. **Done** saves the layout locally. **Undo** reverses one step and **Cancel** discards the edit. Narrow screens temporarily use two columns.

Right-click the menu bar icon and open **Polling Settings → Providers**. Click an icon to select a local PNG or JPEG up to 5 MiB and 4096 pixels on its longest side. Your image overrides the plugin icon for that channel and applies immediately on this Mac. Gemini and Claude have separate icons; the undo button restores the default for just that channel.

## Supported Providers

`ai-quota-daemon` detects local sign-ins and command-line tools. Seven built-in provider plugins cover up to eight quota channels. Antigravity shows Gemini and third-party Claude side by side on one card. Native Claude Code has its own card. The windows shown depend on what each service returns.

| Provider | Detection Source | Displayed Windows & Credits |
|---|---|---|
| **Codex** | `~/.codex/auth.json` | Usually 5h / weekly, also recognizes daily or monthly windows |
| **Claude Code** (native Anthropic) | Existing Claude Code sign-in with a Claude.ai Pro, Max or Team subscription (OAuth) | Read-only five-hour (`5h`) and weekly (`7d`) quota. Hidden automatically when no account is detected. |
| **Antigravity (Gemini / Claude)** | `agy` CLI (`$AGY_BIN` / `PATH` / `~/.local/bin/agy`) | Gemini and Claude side by side (5h / weekly) |
| **Kimi** | `~/.kimi/credentials/kimi-code.json` (auto-refresh supported) | Shared monthly / weekly / daily / 5h balances and their reset times |
| **Alibaba Bailian (Token Plan)** | `bl` CLI (`$BL_BIN` / `PATH` / `~/.local/bin/bl`) | Monthly / weekly / 5h remaining % and credits when available |
| **MiniMax** | `$MINIMAX_CODING_API_KEY` / `~/.config/ai-quota-hud/minimax.json` / `~/.kimi/config.toml` | Weekly / 5h quotas & reset times |
| **WorkBuddy** | Built-in WKWebView sign-in via menu bar / Toolbox | Monthly credits (remaining / total) & reset date |

**Native Claude Code** (`claude-code`) reads your existing sign-in without refreshing or rewriting credentials. If you see **Relogin**, sign in again in Claude Code. Reset Radar shows `@ClaudeDevs` notices only on this card, and only when it detects a local Claude Code account. Antigravity’s third-party Claude channel (`agy-claude`) has a separate quota and receives none of these notices.

Kimi reports a shared monthly limit for Kimi and Kimi Code. The monthly gauge uses `usages.limit_month_total` from `/coding/v1/usages`, with `(1 - used_ratio) × 100%` remaining. Its reset time comes only from that entry’s `reset_time` and stays blank if missing or invalid. The `limit_month_code` breakdown is already included and never counts as a separate limit.

If the total is invalid or only the Code breakdown is present, valid weekly, 5h, and other returned windows remain visible. Neither a previous monthly gauge nor the web coding quota fills that gap. When both shared monthly fields are absent, the collector still accepts legacy monthly windows from the same API response. Failed requests keep the prior timestamp and flag the error.

Matching weekly and 5h reset times cannot establish that a local snapshot belongs to the current account. The collector no longer reads `kimi-monthly-source.json` or its target files and leaves them in place. Users who relied on those files will see no monthly gauge until the API reports a valid monthly window.

---

## Multi-Account & Reliability Updates

Codex and Antigravity use isolated per-account probes. Each registered account has its own readings. You can use them without installing the routing bridge.

1. Open **Accounts → + Sign In**. Choose **Sign In via Browser** or **Sign In via Terminal**. Advanced import also accepts an existing configuration directory.
2. **Showing** marks the selected account. Choose **Show in HUD** on another row, or use the arrows on the hover card. This changes the displayed quota and leaves the CLI default login alone.
3. In the terminal UI (TUI), `ai-quota-tui` shows readable account prefixes. Use `,` and `.` to move backward or forward on the first channel that supports switching. For another channel, press `a`, select it with `[` or `]`, then choose an account with the arrow keys and press Enter.

<p align="center">
<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/assets/en/accounts-dark.png">
  <img src="docs/assets/en/accounts-light.png" width="472" alt="Two isolated Codex accounts and browser or terminal sign-in options">
</picture>
</p>

### Optional AO routing

The optional [Agent Orchestrator (AO) bridge](plugins/ao-bridge/README.md) exposes **Worker / Researcher / Planner / Reviewer**. Researcher has a separate pool for top-tier reasoning models. In the terminal dashboard, `/` cycles pools, `m` opens the editor and `[` / `]` change roles.

- **Reading a candidate card.** The first line shows the model, reasoning effort, `fast` flag when enabled, and live score. The second line shows the provider’s color icon, the full readable account prefix and remaining quota. For a single account, the provider name can take the place of the prefix.
- **Parallel accounts.** With two or more eligible accounts, an automatic row can yield several candidates for one model. D'Hondt rotation accounts for recent assignments and active jobs, first choosing a provider/account bucket, then a model. The two GPT Pro rows below have separate scores.
- **Monthly-only plans.** With pacing and provider protection on, a plan without a native weekly window uses a rolling weekly allowance of 25% of its monthly quota. When that allowance runs out, `exhausted` excludes the candidate even from low-quota fallback. In the example, WorkBuddy still has 67% of its monthly credit, but its weekly allowance has run out.

<p align="center">
<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/assets/en/routing-dark.png">
  <img src="docs/assets/en/routing-light.png" width="400" alt="Four role pools, two GPT Pro accounts and an exhausted weekly budget">
</picture>
</p>

- **Dynamic timeouts & non-blocking snapshots.** Default provider budgets are now **Codex `30s` / `1` retry**, **Antigravity `75s` / `1` retry**, and **Bailian `30s` / `0` retries** (with the previous `15s` Bailian fallback clamp removed); other built-in providers stay at `15s` / `0` retries. `AIQuotaHUD.app` computes its manual refresh deadline dynamically from the active config as `clamp(max(timeout × (retries + 1)) + 30s, 90s, 360s)`. In the optional `ao-bridge`, `GET /v1/snapshot` tracks post-build stamps for self-written files and performs byte/generation-idempotent cache writes to avoid rebuild loops, while external `account-links.json` updates still invalidate immediately.
- **Transient Antigravity auth retry & pool save error separation.** When a registered Antigravity account (default login or isolated slot with an existing token file) hits a transient `auth_blocked` probe, the daemon waits briefly and retries once within the remaining timeout budget before marking the account **Relogin**, recording only a sanitized reason code (`browser_blocked` or `cli_keyword:<keyword>`) in `daemon.log`. In the HUD and TUI model-pool editors, `POST /v1/pools/update` allows `25s` and stays fail-closed while clearly separating preview/snapshot timeouts (`rotation.error`, `snapshot_stale`, `snapshot_unavailable`, `503 POOL_REFRESH_TIMEOUT`, and request timeouts) from true configuration source mismatches.
- **Account-link routing & `codebuddy-cli` model discovery.** Optional `plugins/ao-bridge` supports verified bijective account links (`ao-pool.py accounts link/unlink`), passes real anonymous single-account quota readings through to unpaired default accounts without claiming pairing, hides raw automatic account hashes (such as `aoa_*`) on single-account HUD candidate rows while keeping aliases, organizations, strict bindings, and multi-account labels visible, and discovers `codebuddy-cli` models dynamically from the local CLI (`8s` timeout, `300s` success TTL cache) alongside non-blocking background catalog fetches on `GET /v1/pools`.

---

## Extensible Toolbox and AI-Native Workflow

- `native` includes **2FA TOTP** (shared securely via macOS Keychain), **WorkBuddy sign-in** and **Polling Settings**.
- `web_url` embeds a web page with optional health checks (`healthUrl`) and auto-launch (`startCmd`).
- `web_bundle` runs local HTML/JS apps under `aihud-bundle://` with `window.AIHUD` theme and clipboard bridge.
- `command` renders a script’s `CommandCardPayload` JSON as native metric tiles, progress bars, status badges, and action buttons.

### Adding tools with MCP and the Agent Skill

Run `./install.sh --with-mcp --with-skill` to install the Model Context Protocol (MCP) server and Agent Skill. Configure a client to use **8 MCP tools** (`quota_status`, `quota_refresh`, `toolbox_list`, `toolbox_scaffold`, `toolbox_validate`, `toolbox_add`, `toolbox_update`, `toolbox_remove`) to scaffold, test-run, and register custom tools.

> Try asking your assistant to create a Docker status card, validate it and add it to the toolbox.

<details>
<summary>MCP client configuration (Claude Desktop / Cursor / Claude Code / Codex)</summary>

Use the configuration for your client after running `./install.sh --with-mcp` or `bash mcp/install.sh`. If the client does not expand `~`, use the absolute path printed by the installer.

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

---

## Architecture & Plugin Ecosystem

The SwiftUI HUD, Rich terminal dashboard and MCP server read the same local snapshot. Automatic polling pauses when the screen locks. Failed probes can retain the last reading and mark it stale. When the optional routing bridge is online, the overview can show a separate routing card. It takes no ring slot.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/assets/en/architecture-dark.png">
  <source media="(prefers-color-scheme: light)" srcset="docs/assets/en/architecture-light.png">
  <img src="docs/assets/en/architecture-light.png" alt="FuelBar collects quota through seven built-in plugins and an optional per-provider proxy guard. The HUD, terminal and MCP server share one local snapshot. Reset Radar and the routing bridge are optional.">
</picture>

### Adding a provider

Add one reviewed Python file to the [providers package](daemon/ai_quota_daemon/providers/). The collector discovers modules directly in this package at startup. Plugins run with the collector’s permissions, so install only code you trust.

With the proxy guard on, a plugin must explicitly accept and use `proxy_route`. The daemon skips older plugins that lack this parameter and keeps their last readings.

A plugin can define multiple channels, each with its own name, ordered windows and default icon. The HUD and terminal read these declarations from `provider_registry` in the snapshot. MCP also recognizes custom windows. Once all components are up to date, install the new module, restart the collector and refresh. No HUD rebuild is needed. See the [contribution guide](CONTRIBUTING.md) and [two-channel example](daemon/tests/fixtures/orbit.py).

### Ecosystem and extension guides

| Module | Purpose | Documentation |
|---|---|---|
| **AO Routing Bridge** | Four role pools, account rotation and pacing previews | [plugins/ao-bridge/README.md](plugins/ao-bridge/README.md) |
| **MCP Server** | Zero-dependency Python stdlib JSON-RPC 2.0 server | [mcp/README.md](mcp/README.md) |
| **Agent Skill & Tool Dev** | `CommandCardPayload`, `window.AIHUD`, and starter templates | [SKILL.md](skills/mac-ai-quota-widget/SKILL.md) · [tool-development.md](skills/mac-ai-quota-widget/references/tool-development.md) |
| **Contributing** | Add provider cards, optional plugins, or toolbox templates | [CONTRIBUTING.md](CONTRIBUTING.md) · [docs/README.md](docs/README.md) |

---

## Keyboard Shortcuts

<details>
<summary>Menu Bar HUD & Terminal TUI Controls</summary>

- **Menu Bar HUD (`AIQuotaHUD.app`)**: Left-click icon to toggle popover; right-click icon or card to stream-refresh, pause/resume auto-refresh, open Toolbox / 2FA / Polling Settings, sign in to WorkBuddy, launch TUI, snap under menu bar, or toggle desktop/always-on-top pinning.

- **Account and language shortcuts** — `,` / `.` switch accounts, `s` then `g` changes the language, and `/` cycles role pools.
- **Terminal dashboard (`ai-quota-tui`)** — `--once` for one frame · `--compact` for compact mode · `r` reload snapshot · `R` probe all providers · `p` pause/resume auto-refresh · `s` open/close the Polling Settings panel (`↑`/`↓` or `j`/`k` select row, `-`/`+` or `[`/`]` adjust, `l`/`Space` cycle lanes on a lane row or toggle the guard on a [proxy row](#per-provider-local-proxy-guard), `r` restores defaults, `0` types a digit on proxy rows and restores defaults elsewhere, `s`/`Esc` back) · `v` compact/full view · `Tab` / `[` / `]` switch routing tabs & pools (when bridge is active) · `q` / `Esc` quit.

</details>

## Hot Collection Config (`~/.config/ai-quota-hud/daemon-config.json`)

Polling lanes and intervals (`polling_lanes`), provider assignments (`provider_lanes`), local proxy settings (`proxy`), timeouts and retries live in one hot-reloadable file. The daemon exports `provider_registry` in each snapshot so HUD and TUI sync dynamically with registered plugins, and re-reads the config between polls. **Changing polling settings requires no LaunchAgent restart.**

### Per-Provider Local Proxy Guard

Each provider has its own switch and port. The guard is off by default, so polling follows your system network settings. When enabled, the daemon uses an HTTP `CONNECT` tunnel through `127.0.0.1:<port>` and sets the same local proxy for command-line tools. **If the port is unreachable, polling fails closed. The daemon skips providers on that port, keeps their last readings and never falls back to a direct connection.** Providers on other ports keep refreshing.

- **Menu bar** — Right-click the icon, open **Polling Settings → Providers** and click **Local Proxy**. Dividers separate the providers. Each has its own switch and `127.0.0.1 : <port>` field. Enter a port or click **Read System Proxy** to copy the local HTTP or HTTPS port from macOS into the draft. Reading the port leaves the switches unchanged. Turn on the switch for your provider and click **Save Settings**. The switch stays blue when the HUD loses focus.
- **Terminal** — Press `s` in `ai-quota-tui` and select the provider’s local proxy row. Type a port or press `p` to read the system proxy port. Press `Enter` to save it, then `Space` or `l` to enable the guard. Moving away or exiting discards an unconfirmed port.
- **Config file** — Merge the following `proxy` entry into `~/.config/ai-quota-hud/daemon-config.json`, keeping other settings intact. Use an integer from `1` to `65535`. An omitted port defaults to `7890`. Changes take effect on the next poll.

```json
{
  "proxy": {"codex": {"enabled": true, "port": 7892}}
}
```

If your proxy maps different ports to fixed exit IPs in different regions, you can use `7892` for Codex and set `claude-code` to `7893`. All accounts under a provider share its port, as do both Antigravity channels. Reset Radar uses no account credentials and has no proxy switch.

### Custom polling lanes

- **Defaults & ranges.** Out of the box there are two lanes: `fast` (Fast, 300s / 5 min) and `slow` (Slow, 600s / 10 min). Antigravity defaults to `slow` (75s timeout, 1 retry); Codex defaults to `fast` (30s timeout, 1 retry); Bailian defaults to `fast` (30s timeout, 0 retries); other built-in providers default to `fast` (15s timeout, 0 retries). Every lane accepts **1–120 minutes (60–7200s)**, timeouts **5–180s**, and retries **0–3**. Manual refresh in the HUD dynamically scales its deadline from those configured budgets (`90s–360s`).
- **Manage lanes in the HUD.** In **Polling Settings**, click **+ Add Lane** to add a custom lane, use the pencil icon to rename it (1–24 printable characters) or pick presets (`1`, `5`, `10`, `20`, `60` min), and adjust minutes with `−` / `+`. Deleting an unused lane removes it immediately; deleting an in-use lane prompts you inline (**Move to**) to reassign its providers first (at least one lane must remain).
- **Provider-level dropdown assignment.** Under **Providers**, assign each provider through its **Lane** dropdown, then click **Save Settings** to hot-reload. Bindings stay keyed by `provider_id` and `lane.id`, so all channels from the same provider (such as Antigravity’s Gemini and Claude) share one polling schedule. **Restore Defaults** stages a reset back to `fast` and `slow` until you save.
- **TUI & CLI support.** Press `s` in `ai-quota-tui` to adjust intervals (1–120 min) for all existing lanes, timeouts, and retries, and press `l` / `Space` on a lane row to cycle through existing lanes. Restoring polling defaults also turns off all proxy guards. From the CLI, run `ai-quota-daemon config get` to list lane IDs, then assign any existing lane with `--lane PROVIDER=LANE_ID`. Creating, renaming, and deleting custom lanes is done in the HUD Polling Settings page.
- **Locking & independence.** All three interfaces share the `daemon-config.json.lock` file lock, preserve unknown keys, and never overwrite corrupt JSON. Legacy `fast_interval_sec` / `slow_interval_sec` keys remain emitted when those lanes exist. Period colors (`period-colors.json`) and custom icons are separate from collection settings, and manual refresh stays independent of auto-refresh pause.

```bash
ai-quota-daemon config get                                   # merged effective config + lane IDs + file path
ai-quota-daemon config set --fast-interval 240 \
    --timeout antigravity=50 --retry kimi=2 \
    --lane bailian=slow                                      # validated, atomic write (0700 dir / 0600 file)
ai-quota-daemon config reset                                 # restore default lanes and disable proxy guards
```

Providers accept aliases (`agy` / `bailian` / `codebuddy` / `kimi-code`) plus any valid plugin ID. `--fast-interval` and `--slow-interval` apply when the `fast` or `slow` lanes exist.

## Privacy & Security

1. **Local execution.** Snapshots stay on your Mac. The app sends no telemetry. Quota checks contact the relevant providers, and external pages and scripts may use the network.
2. **Least-Privilege Persistence**: Snapshots, polling configs, and sessions are written atomically (`0700` dir / `0600` file) under `~/.config/ai-quota-hud/`. Period colors are stored locally with the same permissions at `~/Library/Application Support/AIQuotaHUD/period-colors.json`.
3. **Keychain Storage**: 2FA TOTP secrets are stored in macOS Keychain with in-session memory caching to minimize prompts.
4. **Redaction & Sandbox**: Error logs redact credentials automatically, and `web_bundle` pages are strictly confined to their bundle root via `aihud-bundle://`.

## Support & Contributing

To give the project a **★ Star**, open [the repository](https://github.com/leo-good-staff/FuelBar) and click **Star**. The HUD and menu bar context menus, Toolbox, and terminal settings (`s` then uppercase `G`) open the same page. Only you can star it.

[Open an issue](https://github.com/leo-good-staff/FuelBar/issues/new) to request a provider and tell us which quota windows you need. To share a translation, submit your [language pack](#hot-pluggable-language-packs) as `locales/<code>.json`.

## License

Licensed under the [MIT License](LICENSE).
