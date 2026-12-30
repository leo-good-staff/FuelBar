<div align="center">

# FuelBar · AIQuotaHUD

**FuelBar 是 Mac 菜单栏里的原生 AI 额度燃油表，可选装重置雷达和多模型配速路由，查看重置倒计时，按余量分配任务。**

[![GitHub Stars](https://img.shields.io/github/stars/leo-good-staff/FuelBar?style=flat-square&logo=github&label=Stars&color=F59E0B)](https://github.com/leo-good-staff/FuelBar)
[![最新发布版本](https://img.shields.io/github/v/release/leo-good-staff/FuelBar?style=flat-square&color=2563EB)](https://github.com/leo-good-staff/FuelBar/releases)
![macOS 14+](https://img.shields.io/badge/macOS-14%2B-111827?style=flat-square&logo=apple&logoColor=white)
![Architecture](https://img.shields.io/badge/Arch-Apple%20Silicon%20%26%20Intel-2563EB?style=flat-square)
![Stack](https://img.shields.io/badge/Stack-SwiftUI%20%2B%20Python%203.11%2B-0EA5E9?style=flat-square)
![Zero Telemetry](https://img.shields.io/badge/Privacy-Zero%20Telemetry-10B981?style=flat-square)
![MCP & Skill](https://img.shields.io/badge/AI%20Native-MCP%20%26%20Skill-8B5CF6?style=flat-square)
![License](https://img.shields.io/badge/License-MIT-64748B?style=flat-square)

[English](README.md) | **简体中文**

[快速开始](#快速开始) · [重置雷达](#热插拔重置雷达与-24h-临期拉满及纯月包防急烧) · [读懂余量](#读懂余量) · [语言包](#外置-json-语言包热插拔) · [周期配色](#周期配色) · [采集通道](#自定义采集通道) · [布局与图标](#布局与图标) · [支持渠道](#支持渠道一览) · [本地代理](#分渠道本地代理守卫) · [多账号与稳定性更新](#多账号与稳定性更新) · [工具箱与 MCP](#可扩展工具箱与-ai-原生工作流) · [架构](#架构与插件生态) · [快捷键](#交互快捷键)

<p align="center">
<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/assets/zh-Hans/capsule-dark.png">
  <img src="docs/assets/zh-Hans/capsule-light.png" width="467" alt="同心周期环和支持两个账号切换的 Codex 悬浮小卡">
</picture>
</p>

<p align="center">
<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/assets/zh-Hans/overview-dark.png">
  <img src="docs/assets/zh-Hans/overview-light.png" width="570" alt="首页的 Antigravity 双栏合卡与可选的 AO 路由卡">
</picture>
</p>

<sub>明暗两套展示图均用原生浮窗和合成数据生成。Antigravity 把 Gemini 和 Claude 并排显示，外层切号同时切换两栏。</sub>

如果 FuelBar 帮你提前发现 5 小时或每周额度快用完了，欢迎[在 GitHub 点颗 ★](https://github.com/leo-good-staff/FuelBar)，让更多 Mac 开发者找到它。

</div>

## 为什么选择 FuelBar？

| 功能 | 能帮你做什么 |
|---|---|
| 原生 macOS 浮窗 | 菜单栏小组件使用 SwiftUI，省去加载 Electron 运行时的内存开销。 |
| 七个内置采集插件 | 同心环显示 Codex、Claude Code、Antigravity、Kimi、百炼、MiniMax 和 WorkBuddy 的余量。悬停可看重置时间。 |
| 多账号隔离 | Codex 和 Antigravity 的 OAuth 登录资料按账号分目录保存。切换展示账号不会改变命令行工具的默认登录。 |
| 本地存储 | 余量快照只保存在本机，文件仅本人可读写（`0600`）。应用不发送遥测数据。 |
| 工具与语言扩展 | 可选装零依赖的模型上下文协议（MCP）服务和 Agent Skill 来添加工具。增删 JSON 语言包无需重启。 |

<a id="30-秒快速开始"></a>

## 快速开始

> 需要 macOS 14+、Xcode Command Line Tools（`xcode-select --install`，提供 `swiftc`）、Python `>= 3.11`（使用终端界面还需安装 `rich`，如 `pip install rich`）。

首次安装可用一行命令将源码放在 `~/.local/src` 下并运行安装脚本。

```bash
git clone --depth 1 https://github.com/leo-good-staff/FuelBar.git ~/.local/src/fuelbar && ~/.local/src/fuelbar/install.sh
```

也可以在当前目录分步下载和安装。

```bash
git clone https://github.com/leo-good-staff/FuelBar.git && cd FuelBar
./install.sh
```

默认安装采集服务 `ai-quota-daemon`、原生浮窗 `/Applications/AIQuotaHUD.app` 和终端仪表盘 `ai-quota-tui`。采集服务与浮窗通过用户级 LaunchAgent 在登录时启动。

1. **单击菜单栏图标**即可显示或隐藏浮窗。先登录常用服务，再点浮窗的刷新按钮。未配置的渠道自动隐藏，WorkBuddy 可从右键菜单连接。
2. 点右上角的 **上箭头** 折叠成同心圆胶囊。悬停圆环看明细，点右侧刷新按钮直接原地更新，点下箭头展开。
3. 点 **编辑布局** 整理首页；从右键菜单或工具箱进入 **采集设置**，可自定义周期配色、渠道图标与采集通道。终端用户可运行 `ai-quota-tui --once` 查看同一份本地快照。

**从旧版升级**时，先进入已有源码目录（按上方一行命令安装的用户可运行 `cd ~/.local/src/fuelbar`，旧版用户沿用原目录即可），再执行 `git pull --ff-only && ./install.sh`。使用 MCP 的用户请加 `--with-mcp`。重新打开终端面板并重启已连接的 MCP 进程，再刷新一次，让各端读到新的渠道声明。

<details>
<summary>安装选项与卸载</summary>

| 命令 | 说明 |
|---|---|
| `./install.sh` | 默认仅安装核心三件套（`daemon` + `HUD` + `TUI`） |
| `--with-mcp` | 额外安装零依赖本地 stdio MCP 服务（`~/.local/bin/ai-quota-mcp`） |
| `--with-skill` | 安装开放式 Agent Skill 至 `~/.agents/skills/mac-ai-quota-widget`（可用 `--skill-dir` 指定路径） |
| `--all` | 安装核心三件套 + MCP + Agent Skill |
| `--with-ao-bridge` | 安装可选的多模型路由插件（需本机另行配置模型池） |
| `--with-reset-radar` | 安装可选的[重置雷达](plugins/reset-radar/README.md)插件，`--all` 不包含此项 |
| `--dry-run` | 仅预览安装步骤与路径，不修改本机系统与配置 |

```bash
# 卸载服务、App 与软链（默认保留 ~/.config/ai-quota-hud/ 下的用户配置与登录态）
./uninstall.sh

# 同时删除 ~/.config/ai-quota-hud/ 下的配置和本地快照
./uninstall.sh --purge-config
```

`--purge-config` 额外清理的范围限于上述配置目录。自定义图标、周期配色和布局偏好单独保存在本机。

</details>

## 热插拔重置雷达与 24h 临期拉满及纯月包防急烧

首次安装可运行 `./install.sh --with-reset-radar`。
已在使用 FuelBar 的用户可在仓库根目录运行 `./plugins/reset-radar/install.sh`，只安装雷达插件。
浮窗和终端无需重启即可显示倒计时。

**在哪里看**

- 展开菜单栏浮窗（HUD），有重置时间的仪表下方会显示 `2d14h`、`42m` 等倒计时。在 `ai-quota-tui` 中，倒计时位于余量百分比右侧。尚未启用的 5 小时窗口显示「待激活」。
- 卡片顶栏的 `⚡` 显示重置预告倒计时。`banked` 重置卡只提醒兑换截止时间，不会触发升档。

重置雷达从 `reset-tracker.com/api/v1/status.json`、`reset-tracker.com/feed.xml` 和 `theresetwars.com/api/resets.json` 三个公开来源获取官方重置公告。

插件默认把重置时间写入仅本人可读写的 `~/.config/ai-quota-hud/reset-radar.json`（权限 `0600`）。连续 15 分钟没有更新，界面和路由自动恢复常规模式。
运行 `./plugins/reset-radar/install.sh --uninstall` 即可停用插件并清除它的全部文件，免重启恢复原有显示和路由。

**24h 临期拉满如何生效**

在可选的 [Agent Orchestrator（AO）桥接插件](plugins/ao-bridge/README.md)中开启配速后，AO 会在周或月额度重置前的最后 24 小时内，优先把新任务分给符合条件的临期账号。
日窗和 5 小时窗重置本身不触发升档。

预告倒计时优先使用计划重置时刻（`scheduledAt`）。没有精确时间时，雷达会采用估算窗口的截止时刻（`estimatedWindowEnd`）。两种情况下，进入最后 24 小时后，卡片顶栏都会显示 `⚡` 倒计时，AO 也可以为符合条件的账号升档。
如果全量重置时间不早于预告发布时间（`latestResetAt >= publishedAt`），雷达会自动撤下这条预告，避免继续按旧预告升档消耗新额度。

- 总余量、对应周或月余量以及适用的折算周预算余量均须 `>5%`。如果有 `5h` 窗口，该窗口余量还须 `≥20%`。
- AO 优先选择同一账号已授权且可用的旗舰模型，并调到模型支持的最高思考档。没有可用旗舰时，只把当前模型的思考档调到最高。

**纯月包如何防止月初急烧**

百炼 Token Plan、WorkBuddy 等没有原生周窗口的月包，即使未装雷达也能使用 AO 配速保护。
开启渠道保护后，AO 同时看整月进度、按月总额 `25%` 折算的滚动周预算和 `8%` 的短窗预算。
短窗预算只剩 `5%` 或更少时，AO 会优先把新任务分给其他账号。这是软避让，所有候选余量都低时仍可回退使用该账号，除非其滚动周预算已耗尽。

## 外置 JSON 语言包热插拔

右键浮窗选择「语言」，或在终端仪表盘按 `[s] -> [g]` 循环切换。两端默认跟随系统，共享 `~/.config/ai-quota-hud/ui-preferences.json` 中的选择。有效的 `AI_QUOTA_LANG` 环境变量优先级更高，例如 `AI_QUOTA_LANG=en ai-quota-tui` 只让这次启动的终端使用英文。

下面用最小的 `ja.json` 添加日语。如果已经有同名文件，请先备份。

```bash
mkdir -p ~/.config/ai-quota-hud/locales
cat > ~/.config/ai-quota-hud/locales/ja.json <<'JSON'
{"version": 1, "code": "ja", "display_name": "日本語", "match_prefixes": ["ja"], "fallback": "en", "messages": {"当前显示": "表示中", "当前显示  {0}": "表示中  {0}"}}
JSON
```

选择「日本語」后，「当前显示」会变成「表示中」，`{0}` 保留账号名。示例未翻译「设为显示」，因此回退到英文 “Show in HUD”。运行时增删改语言包无需重编或重启。首次升级程序后要重启浮窗并重新打开终端仪表盘。

<p align="center">
<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/assets/zh-Hans/languages-dark.png">
  <img src="docs/assets/zh-Hans/languages-light.png" width="1100" alt="同一份快照在英文与简体中文界面中的显示效果">
</picture>
</p>

## 读懂余量

在「采集设置」调整外部胶囊尺寸。缩放从 **80%** 起，默认 **115%**，上限随屏宽变化，最高 **250%**。悬停在 Codex 圆环上，点小卡的 `‹ 1/2 ›` 就能切换小窗和首页展示的账号。

每个渠道最多叠加三个同心周期环。展开首页后，各周期单独显示仪表。

- **周期色与预警色严格分开**。
  - **同心圆弧和下方周期标签**使用**周期色**区分窗口：内置自适应默认色为月（`月`）紫色、周（`周`）蓝色、日（`日`）青色、小时窗口（如 `5h`）玫红色，其他自定义周期为中性灰。
  - **百分比预警色**单独作用在环下方的**百分比数字**、悬停卡的**状态圆点**以及 `+N` 汇总数字上：至少 `50%` 为绿，`20%` 至不足 `50%` 为橙，大于 `0%` 且不足 `20%` 为红。自定义周期颜色不会改变预警阈值或预警色。
- **环序与三环上限**。已知窗口（`month`、`week`、`day`、`<N>h`）按周期由长到短从外向内排列；自定义周期保持声明位置。单个渠道超过三个周期时，圆环最多画三层，优先保留 `月`、`周` 和最低余量周期，悬停卡始终展示全部周期。
- **先看最低余量。** 图中 Codex 月余量 76%、周余量 38%、5 小时余量 92%，因此环下显示 `周 38%` 和周重置时间。余量相同取声明靠前的周期。没有重置时间就留空。
- **区分用尽和缺测。** 空轨道配 `0%` 表示用尽，灰色虚线配 `—` 表示缺测。小于 0.1% 的正值显示为 `<0.1%`。
- **最多七个位置与 `+N` 溢出**。按已保存的首页顺序排列；超过七个渠道时保留前六环，末位 `+N` 按其余渠道最低余量的预警色着色。悬停 `+N` 可逐个查看最低余量及对应重置时间。
- **原地刷新**。点小窗右侧的刷新按钮即可刷新全部渠道，不会展开。刷新中按钮旋转，重复点击不会再发起请求。暂停自动刷新时也能手动刷新，之后仍保持暂停。

### 周期配色

进入 **采集设置 → 周期配色**，可修改全局周期色或按渠道单独覆盖。配色保存在 `~/Library/Application Support/AIQuotaHUD/period-colors.json`（目录 `0700`、文件 `0600`，原子替换），**仅本机即时生效**，无需点击「保存采集设置」，并与采集参数（`daemon-config.json`）完全独立。

<p align="center">
<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/assets/zh-Hans/settings-dark.png">
  <img src="docs/assets/zh-Hans/settings-light.png" width="464" alt="采集通道、外部胶囊尺寸和周期配色">
</picture>
</p>

- **全局配色**。为已安装插件声明的所有周期统一设色（`月`、`周`、`日`、`5h` 及自定义周期；超过 4 个可滚动）。
- **按渠道单独覆盖**。展开 **按渠道单独覆盖**（`已改 X/Y`），可分别调整每个渠道——Gemini 与 Claude 也可各自设色。生效优先级为：**渠道覆盖 → 全局自定义色 → 内置自适应默认色**。
- **还原操作**。每个已改周期旁有单个还原按钮；已改渠道提供 **还原渠道**；顶部 **全部还原** 清空全部自定义色（配色文件损坏时点击全部还原也可恢复可编辑状态）。
- **悬停明细**。悬停圆环可查看全部周期余量、预警圆点、有效的本地重置时间（`MM-dd HH:mm`）、可用积分、过期标签与异常说明。已自定义的周期色会同步着色悬停卡上的周期标签（未自定义的保持中性灰），且指针静止不动时也会即时更新。

## 布局与图标

在首页点 **编辑布局**，选 **二列** 或 **三列**。点 **新建组** 并确认组名，拖动卡片即可排序或跨组移动。蓝线标出松手后的插入位置。点 **完成** 在本机保存，**撤销** 回退一步，**取消** 放弃这次编辑。窄屏会暂用二列。

右键菜单栏图标，进入 **采集设置 → 渠道设置**。点对应图标选择本机 PNG 或 JPEG（不超过 5 MiB，长边不超过 4096 像素），为该渠道覆盖插件默认图标并仅本机即时生效。Gemini 和 Claude 可分别换图，点恢复按钮只还原该渠道的默认图标。

## 支持渠道一览

`ai-quota-daemon` 按本机已有登录状态或命令行工具探测渠道。七个内置采集插件最多显示八个额度渠道。Antigravity 在同一张卡上分栏显示 Gemini 和第三方 Claude，原生 Claude Code 单独成卡。实际周期以服务返回为准。

| 采集插件 | 自动探测来源 | 展示周期与余额信息 |
|---|---|---|
| **Codex** | `~/.codex/auth.json` | 通常为 5h / 周，也可识别日或月周期 |
| **Claude Code**（Anthropic 原生） | 已登录 Claude Code 的 Claude.ai Pro、Max 或 Team 订阅（OAuth） | 只读采集 5 小时（`5h`）和周（`7d`）余量，未检测到账号时自动隐藏 |
| **Antigravity (Gemini / Claude)** | `agy` CLI（`$AGY_BIN` / `PATH` / `~/.local/bin/agy`） | Gemini 与 Claude 双栏合卡，分别显示 5h 和周余量 |
| **Kimi** | `~/.kimi/credentials/kimi-code.json`（支持静默续期） | 共享月总量 / 周 / 日 / 5h 余量与各自的重置时间 |
| **阿里云百炼 (Token Plan)** | `bl` CLI（`$BL_BIN` / `PATH` / `~/.local/bin/bl`） | 月 / 周 / 5h 余量与积分余额（视返回字段而定） |
| **MiniMax** | `$MINIMAX_CODING_API_KEY` / `~/.config/ai-quota-hud/minimax.json` / `~/.kimi/config.toml` | 周 / 5h 双周期额度与重置时间 |
| **WorkBuddy** | 右键「连接 WorkBuddy」或工具箱内「WorkBuddy 账号连接」 | 月周期积分余量（剩余/总额）与重置日 |

**原生 Claude Code**（`claude-code`）只读取已有登录信息，不会刷新或改写凭据。看到「需重登」时，请在 Claude Code 中重新登录。仅当本机已检测到原生账号时，重置雷达才会将 `@ClaudeDevs` 的公告显示在这张卡上。Antigravity 的第三方 Claude（`agy-claude`）使用独立额度，不受这些公告影响。

Kimi 的「月」取自 `/coding/v1/usages` 的 `usages.limit_month_total`，余量为 `(1 - used_ratio) × 100%`。共享月总只取该项的 `reset_time`，缺失或无效时重置时间留空。总量已包含 Kimi 和 Kimi Code 的用量。`limit_month_code` 仅用于解释构成，不再单独扣减或参与最低余量计算。

接口只返回 Code 分项或共享月总无效时，仍展示有效的周和 5h 等窗口，不用历史月值或网页编程额度补月。两个共享月字段都缺失时，仍支持同一次官方响应中的旧月窗口。整次采集失败时，历史读数保留原时间并标记异常。

周和 5h 重置时间吻合也无法证明旧快照属于当前账号。采集端不再读取 `kimi-monthly-source.json` 及其指向的文件，原文件保留。此前仅靠这些文件补月的用户，在接口未提供有效月窗口时将看不到月余量。

---

## 多账号与稳定性更新

Codex 和 Antigravity 使用逐账号隔离探针，各自保存读数。无需安装路由插件即可管理多个账号。

1. 在「账号管理」点「+ 登录账号」，选择「网页登录」或「终端登录」一键添号。已有配置目录也可以用高级导入。
2. 「当前显示」标记正在展示的账号。点另一行的「设为显示」或悬浮小卡上的箭头即可切号。切换仅改变展示的余量，不会更改命令行工具的默认登录账号。
3. 终端仪表盘（TUI）`ai-quota-tui` 显示可读账号前缀，按 `,` 或 `.` 切换首个可切号渠道的展示账号。要切换其他渠道，按 `a` 打开账号详情，用 `[` 和 `]` 选渠道，再用上下箭头选中账号并按 Enter。

<p align="center">
<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/assets/zh-Hans/accounts-dark.png">
  <img src="docs/assets/zh-Hans/accounts-light.png" width="472" alt="两个独立的 Codex 账号与网页登录、终端登录选项">
</picture>
</p>

### 可选的 AO 路由

[Agent Orchestrator（AO）桥接插件](plugins/ao-bridge/README.md) 提供 **Worker / Researcher / Planner / Reviewer** 四个角色。Researcher 使用独立的顶级推理模型池。终端按 `/` 轮换角色，按 `m` 进入编辑器，再用 `[` / `]` 切换角色。

- **读懂两行候选卡片。** 第一行显示模型、思考档位、开启时的 `fast` 标记和实时得分。第二行显示渠道彩色图标、完整的可读账号前缀和剩余额度。只有一个账号时，卡片可以直接显示渠道名。
- **多号并行轮转。** 同一模型有两个以上符合条件的账号时，自动行可以展开为多个候选。D'Hondt 加权轮转会计入近期派单和运行中的任务，先选服务商与账号组成的配额桶，再选桶内模型。图中两行 GPT Pro 分别计分。
- **纯月包滚动周预算。** 开启配速和渠道保护后，没有原生周窗口的月包按月总额的 25% 折算滚动周预算。预算用尽时标记 `exhausted`（已耗尽），即使月余量仍为正，低余量兜底也会跳过该候选。图中 WorkBuddy 的月余量还有 67%，但滚动周预算已经耗尽。

<p align="center">
<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/assets/zh-Hans/routing-dark.png">
  <img src="docs/assets/zh-Hans/routing-light.png" width="400" alt="四角色、两个 GPT Pro 账号与已耗尽的滚动周预算">
</picture>
</p>

- **动态超时与非阻塞快照**：内置默认预算更新为 **Codex `30s` / 重试 `1` 次**、**Antigravity `75s` / 重试 `1` 次**、**百炼 `30s` / 重试 `0` 次**（已移除此前 `15s` 的百炼回退截断），其余内置服务商保持 `15s` / 重试 `0` 次。`AIQuotaHUD.app` 手动刷新超时按当前生效配置动态计算：`clamp(max(timeout × (retries + 1)) + 30s, 90s, 360s)`。可选 `ao-bridge` 的 `GET /v1/snapshot` 通过自写文件构建后时间戳追踪与幂等缓存写入消除重复重建卡顿，同时外部修改 `account-links.json` 仍立即触发重算。
- **Antigravity 瞬态重登防抖与模型池保存错误区分**：已登记的 Antigravity 账号（默认登录或带现有令牌文件的隔离槽位）首次命中瞬态 `auth_blocked` 时，会在剩余超时预算内短暂等待并原地复试 1 次，连续两次失败才标「需重登」，并在 `daemon.log` 仅记脱敏原因码（`browser_blocked` 或 `cli_keyword:<关键词>`）。HUD 与 TUI 的模型池编辑提交将 `POST /v1/pools/update` 超时放宽至 `25s`，保存前校验保持 fail-closed，同时将预览刷新超时、快照暂不可用/过期、写后刷新超时与请求超时同真正的配置来源不一致区分提示。
- **账号关联路由与 `codebuddy-cli` 动态模型目录**：可选 `plugins/ao-bridge` 支持双边校验的账号关联管理（`ao-pool.py accounts link/unlink`），允许未配对默认账号透传匿名单号真实读数（不伪称已配对）；HUD 在单号自动路由场景隐藏原始 `aoa_*` 哈希标签（保留别名、组织、严格绑定与多号区分）；`GET /v1/pools` 在后台异步拉取动态模型目录，其中 `codebuddy-cli` 从本机 CLI 自动发现（超时 `8s`，成功缓存 TTL `300s`）。

---

## 可扩展工具箱与 AI 原生工作流

- `native` 内置 **2FA 验证码**（与 macOS 钥匙串安全互通，支持二维码/密钥导入）、**WorkBuddy 账号连接** 和 **采集设置**。
- `web_url` 可嵌入网页，支持本地服务健康探测（`healthUrl`）与自动拉起（`startCmd`）。
- `web_bundle` 通过 `aihud-bundle://` 在限定目录内运行本地 HTML/JS 应用，支持 `window.AIHUD` 主题同步与剪贴板桥接。
- `command` 将脚本输出的 JSON（`CommandCardPayload`）渲染为原生指标卡、进度条、状态标签与交互按钮。

### 用 MCP 和 Skill 添加工具

用 `./install.sh --with-mcp --with-skill` 安装模型上下文协议（MCP）服务和 Agent Skill，配置客户端后即可调用 **8 个标准 MCP 工具**（`quota_status`、`quota_refresh`、`toolbox_list`、`toolbox_scaffold`、`toolbox_validate`、`toolbox_add`、`toolbox_update`、`toolbox_remove`）生成脚手架、校验并注册工具。

> 试试让编程助手写一个显示本机 Docker 容器状态的脚本卡片，校验后添加到工具箱。

<details>
<summary>MCP 客户端即贴配置（Claude Desktop / Cursor / Claude Code / Codex）</summary>

运行 `./install.sh --with-mcp` 或 `bash mcp/install.sh` 后，按需加入对应客户端配置。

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
*(若客户端不自动展开 `~`，请替换为 `bash mcp/install.sh` 输出的绝对路径。)*

**Claude Code (CLI)**
```bash
claude mcp add --transport stdio ai-quota -- ~/.local/bin/ai-quota-mcp
```

**Codex (`~/.codex/config.toml`)**
```toml
[mcp_servers.ai-quota]
command = "$HOME/.local/bin/ai-quota-mcp" # 请替换为 bash mcp/install.sh 打印的本机绝对路径
```

</details>

---

## 架构与插件生态

SwiftUI 浮窗、Rich 终端面板和 MCP 服务共用本地快照。采集服务在锁屏时暂停自动刷新，采集失败时可保留上次读数并标记过期。可选路由桥在线时，首页可显示独立的路由卡片，不占用折叠条的渠道位置。

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/assets/zh-Hans/architecture-dark.png">
  <source media="(prefers-color-scheme: light)" srcset="docs/assets/zh-Hans/architecture-light.png">
  <img src="docs/assets/zh-Hans/architecture-light.png" alt="FuelBar 的七个内置插件经分渠道代理守卫和采集服务生成本地快照，浮窗、终端和 MCP 共用读数。重置雷达与路由桥可选装。">
</picture>

### 添加采集插件

在 [providers](daemon/ai_quota_daemon/providers/) 包内新增一个经过审查的 Python 文件，就能接入自定义服务。采集服务启动时自动发现同级模块。插件以采集服务的权限运行，只安装可信代码。

开启代理守卫后，插件必须显式声明并使用 `proxy_route`。采集服务会跳过未声明该参数的旧插件，保留上次读数。

一个插件可提供多个渠道，分别声明名称、有序周期和默认图标。采集服务将声明写入快照的 `provider_registry`，浮窗和终端据此展示，MCP 也能识别自定义周期。各端升级后，再添加插件只需安装模块、重启采集服务并刷新，无需重编浮窗。详见[贡献指南](CONTRIBUTING.md)和[双渠道示例](daemon/tests/fixtures/orbit.py)。

### 生态与扩展文档

| 模块 | 说明 | 文档入口 |
|---|---|---|
| **AO 路由插件** | 可选四角色模型池与升降档预览（默认不启用） | [plugins/ao-bridge/README.md](plugins/ao-bridge/README.md) |
| **MCP 服务** | 零依赖 Python stdlib JSON-RPC 2.0 服务与 8 工具规范 | [mcp/README.md](mcp/README.md) |
| **Agent Skill & 工具开发** | `CommandCardPayload` 协议、`window.AIHUD` 与脚本模板 | [SKILL.md](skills/mac-ai-quota-widget/SKILL.md) · [tool-development.md](skills/mac-ai-quota-widget/references/tool-development.md) |
| **贡献与 PR 指南** | 新增 Provider 卡片、独立可选插件或工具箱模板 | [CONTRIBUTING.md](CONTRIBUTING.md) · [docs/README.md](docs/README.md) |

---

## 交互快捷键

<details>
<summary>展开查看菜单栏 HUD 与终端 TUI 常用操作</summary>

### 菜单栏浮窗 (`AIQuotaHUD.app`)
- **左键菜单栏图标**：显示 / 隐藏桌面浮窗（显隐与坐标自动持久化）
- **右键菜单栏图标或卡片**：立即并发流式刷新、暂停/开启自动刷新、打开工具箱 / 2FA 验证码 / 采集设置、连接 WorkBuddy、在终端打开 TUI、贴靠菜单栏下方、切换桌面层/始终置顶

### 终端仪表盘 (`ai-quota-tui`)
- `ai-quota-tui`：启动实时交互面板（`--once` 输出单帧退出、`--compact` 紧凑视图）
- `r`：重载本地快照 &nbsp;|&nbsp; `R`：触发全渠道并发探测 &nbsp;|&nbsp; `p`：暂停/恢复自动刷新
- `,` / `.` 切换展示账号，`s` 后按 `g` 切换语言，`/` 轮换角色池。
- `s`：打开 / 关闭「采集设置」面板（`↑`/`↓` 或 `j`/`k` 选行，`-`/`+` 或 `[`/`]` 调整，`l`/`空格` 在通道行切换采集通道，在[代理行](#分渠道本地代理守卫)开关代理，`r` 恢复默认，`0` 在代理行输入数字、在其他行恢复默认，`s`/`Esc` 返回）
- `v`：切换完整/紧凑模式 &nbsp;|&nbsp; `Tab` / `[` / `]`：切换底部扩展面板或角色池（仅可选插件运行时生效） &nbsp;|&nbsp; `q` / `Esc`：退出

</details>

## 采集热配置（`~/.config/ai-quota-hud/daemon-config.json`）

采集通道及间隔（`polling_lanes`）、服务商的通道分配（`provider_lanes`）、本地代理（`proxy`）、超时与重试集中在一个可热加载的配置文件里；守护进程在快照 `provider_registry` 中动态同步所有已注册插件并在轮询间隙重读配置，**修改采集参数无需重启 LaunchAgent**。

### 分渠道本地代理守卫

每个服务商都有独立开关和端口，默认关闭，沿用系统网络。开启后，采集服务通过 `127.0.0.1:<port>` 建立 HTTP `CONNECT` 隧道，并为命令行工具设置同一回环代理。**端口不通时，采集服务会跳过使用该端口的渠道，保留上次读数，绝不回退到直连。** 其他端口的渠道照常刷新。

- **菜单栏浮窗** — 右键菜单栏图标，打开 **采集设置 → 渠道设置**，点击 **本地代理** 展开。各渠道用分隔线分组，每组都有独立开关和 `127.0.0.1 : <port>` 端口输入框。手动输入端口，或点 **读取系统代理** 填入 macOS 当前的本地 HTTP 或 HTTPS 代理端口。读取操作只填草稿，保留各开关的状态。打开所需渠道的开关，再点 **保存采集设置**。即使浮窗失去焦点，已开启的开关也会保持亮蓝色。
- **终端** — 在 `ai-quota-tui` 按 `s`，选中服务商的本地代理行。输入端口或按 `p` 读取系统代理端口，按 `Enter` 保存，再按 `空格` 或 `l` 开启。移到别行或退出会丢弃未确认的端口。
- **配置文件** — 将下面的 `proxy` 配置合并到 `~/.config/ai-quota-hud/daemon-config.json`，保留其他设置。端口须为 `1` 到 `65535` 的整数，省略时默认 `7890`。修改在下轮采集生效。

```json
{
  "proxy": {"codex": {"enabled": true, "port": 7892}}
}
```

若代理软件已将不同监听端口绑定到不同地区的固定出口 IP，可让 Codex 使用 `7892`，再为 `claude-code` 指定 `7893`。同一服务商的所有账号共用端口，Antigravity 的两栏也共用一个端口。重置雷达不使用账号凭据，没有代理开关。

### 自定义采集通道

- **默认值与范围**。默认提供 `fast`（快通道，300s / 5 分钟）与 `slow`（慢通道，600s / 10 分钟）；Antigravity 默认归属慢通道（超时 75s、重试 1 次），Codex 默认归属快通道（超时 30s、重试 1 次），百炼默认归属快通道（超时 30s、不重试），其余内置服务商归属快通道（超时 15s、不重试）。所有通道间隔均支持 **1–120 分钟（60–7200 秒）**，服务商超时 **5–180 秒**，重试 **0–3 次**。浮窗手动刷新截止时间按当前生效配置动态计算（`90s–360s`）。
- **在浮窗中增删改与改派**。打开 **采集设置**，点 **+ 新增通道** 创建自定义通道；点铅笔图标改名（1–24 个可打印字符）或选择预设（`1`、`5`、`10`、`20`、`60` 分钟），用 `−` / `+` 调整分钟数。删除未占用的通道会立即移除；删除仍有服务商占用的通道时，会展开行内 **改派至** 下拉栏，选定目标通道后点 **确认删除**（至少保留一条通道）。
- **按服务商下拉分配与保存**。在 **渠道设置** 中通过每个服务商的 **通道** 下拉菜单分配通道，完成后点 **保存采集设置** 热生效。绑定键稳定为 `provider_id` + `lane.id`，同一服务商的多个渠道（如 Antigravity 的 Gemini 与 Claude）共用一个采集计划。**恢复采集默认值** 会暂存重置为快、慢两条通道，保存后生效。
- **保留 TUI 与 CLI**。在终端按 `s` 可调整已有通道间隔（1–120 分钟）、超时与重试，在通道行按 `l` / `空格` 循环分配已有通道。恢复采集默认值时也会关闭所有服务商的代理守卫。命令行先用 `ai-quota-daemon config get` 查看通道 ID，再用 `--lane PROVIDER=LANE_ID` 分配已有通道。新增、改名和删除自定义通道在浮窗「采集设置」中完成。
- **锁与独立性**。三端共用 `daemon-config.json.lock` 文件锁，保留未知字段，不会覆盖损坏的 JSON；`fast` / `slow` 存在时继续兼容输出 `fast_interval_sec` / `slow_interval_sec`。周期配色（`period-colors.json`）与自定义图标同采集参数相互独立，手动刷新与自动刷新暂停状态也相互独立。

```bash
ai-quota-daemon config get                                   # 合并后的有效配置 + 通道 ID + 文件路径
ai-quota-daemon config set --fast-interval 240 \
    --timeout antigravity=50 --retry kimi=2 \
    --lane bailian=slow                                      # 校验后原子写入（目录 0700 / 文件 0600）
ai-quota-daemon config reset                                 # 恢复默认快、慢通道并关闭代理守卫
```

服务商支持 `agy` / `bailian` / `codebuddy` / `kimi-code` 等别名及合法自定义插件 ID。`--fast-interval` / `--slow-interval` 在 `fast` / `slow` 通道存在时可用。

## 隐私与安全原则

1. **本地运行**。额度快照保存在本机，应用不发送遥测。采集会访问相应服务，外部网页和脚本也可能联网。
2. **本地文件权限**：配置目录 `0700`、快照、采集配置与会话文件 `0600` 原子写入 `~/.config/ai-quota-hud/`；周期配色以相同权限本地保存在 `~/Library/Application Support/AIQuotaHUD/period-colors.json`。
3. **钥匙串安全隔离**：2FA TOTP 密钥存入 macOS Keychain（支持当前会话内存缓存减少重复授权弹窗）。
4. **脱敏与沙箱边界**：错误输出自动脱敏敏感凭据，本地 HTML 工具箱通过 `aihud-bundle://` 严格限定在沙箱根目录内访问。

## 支持与参与

想支持项目，欢迎在[仓库首页](https://github.com/leo-good-staff/FuelBar)点 **★ Star**。右键点击浮窗或菜单栏图标、打开工具箱，或在终端按 `s` 后按大写 `G`，都能找到仓库入口。应用只打开页面，是否点 Star 由你决定。

希望支持新渠道，欢迎[提交 Issue](https://github.com/leo-good-staff/FuelBar/issues/new)，写明服务名称和想看的额度周期。也欢迎按[语言包说明](#外置-json-语言包热插拔)提交 `locales/<code>.json`，分享你的翻译。

## License

基于 [MIT License](LICENSE) 开源。
