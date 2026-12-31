<div align="center">

# FuelBar (AIQuotaHUD)

**在 Mac 菜单栏一眼看清各家 AI 服务还剩多少额度、何时重置。**

[![GitHub Stars](https://img.shields.io/github/stars/leo-good-staff/FuelBar?style=flat-square&logo=github&label=Stars&color=F59E0B)](https://github.com/leo-good-staff/FuelBar)
[![最新发布版本](https://img.shields.io/github/v/release/leo-good-staff/FuelBar?style=flat-square&color=2563EB)](https://github.com/leo-good-staff/FuelBar/releases)
![macOS 14+](https://img.shields.io/badge/macOS-14%2B-111827?style=flat-square&logo=apple&logoColor=white)
![Architecture](https://img.shields.io/badge/Arch-Apple%20Silicon%20%26%20Intel-2563EB?style=flat-square)
![Stack](https://img.shields.io/badge/Stack-SwiftUI%20%2B%20Python%203.11%2B-0EA5E9?style=flat-square)
![Zero Telemetry](https://img.shields.io/badge/Privacy-Zero%20Telemetry-10B981?style=flat-square)
![MCP & Skill](https://img.shields.io/badge/AI%20Native-MCP%20%26%20Skill-8B5CF6?style=flat-square)
![License](https://img.shields.io/badge/License-MIT-64748B?style=flat-square)

[English](README.md) | **简体中文**

[快速开始](#快速开始) · [支持渠道](#支持渠道) · [界面](#界面与定制) · [多账号](#多账号管理) · [采集与代理](#采集设置与本地代理) · [可选插件](#可选插件) · [工具箱与 MCP](#可扩展工具箱与-mcp) · [架构](#架构与扩展)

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

<sub>明暗两套截图均使用原生菜单栏浮窗（HUD）和示例数据。Antigravity 的 Gemini 和 Claude 两栏共用一个账号切换器。</sub>

欢迎[在 GitHub 给 FuelBar 点颗星](https://github.com/leo-good-staff/FuelBar)，让更多 Mac 用户找到它。

</div>

## 为什么选择 FuelBar？

| 特性 | 用途 |
|---|---|
| 原生 Mac 应用 | 菜单栏组件用 SwiftUI 构建，省去加载 Electron 运行时的开销。 |
| 七个内置插件 | 同时查看最多八个渠道的余量，悬停在圆环上就能看到重置时间。 |
| 多账号隔离 | 切换 Codex 或 Antigravity 的展示账号，命令行仍沿用原来的登录。 |
| 本地存储 | 余量快照仅当前用户可读写，应用不发送遥测数据。 |
| 可选扩展 | 订阅重置预告、按余量分配任务，也可以添加工具或加载语言包。 |

## 快速开始

支持搭载 Apple 芯片或 Intel 处理器的 Mac，系统需为 macOS 14 或更高版本。
请准备 Python 3.11 或更高版本，并运行 `xcode-select --install` 安装含 `swiftc` 的 Xcode 命令行工具。
使用终端仪表盘（TUI）还需运行 `pip install rich` 安装 Rich。

### 安装 FuelBar

运行下面一行命令，即可将源码下载到 `~/.local/src/fuelbar` 并安装。

```bash
git clone --depth 1 https://github.com/leo-good-staff/FuelBar.git ~/.local/src/fuelbar && ~/.local/src/fuelbar/install.sh
```

也可以在当前目录分步下载和安装。

```bash
git clone https://github.com/leo-good-staff/FuelBar.git
cd FuelBar
./install.sh
```

默认安装采集服务 `ai-quota-daemon`、浮窗 `/Applications/AIQuotaHUD.app` 和终端仪表盘 `ai-quota-tui`。
用户级 LaunchAgent 会在登录时启动采集服务和浮窗。

### 三步上手

1. **连接服务**：单击菜单栏图标打开浮窗，登录常用服务后点刷新。未配置的渠道会自动隐藏。
   使用 WorkBuddy 时，右键点击图标，选择「连接 WorkBuddy」。
2. **查看余量**：点右上角的上箭头，将浮窗折叠成胶囊。悬停在圆环上查看明细，点右侧按钮刷新，点下箭头展开。
3. **调整显示**：点「编辑布局」排列卡片。从右键菜单或工具箱打开「采集设置」，调整配色、图标和采集间隔。
   运行 `ai-quota-tui --once` 可在终端查看同一份读数。

### 升级

进入原来的源码目录（一键安装可用 `cd ~/.local/src/fuelbar`），运行 `git pull --ff-only && ./install.sh`。
使用 MCP 时请加上 `--with-mcp`。重新打开浮窗和终端仪表盘，重启已连接的 MCP 服务，再刷新一次，让各端加载新的渠道定义。

<details>
<summary>安装选项与卸载命令</summary>

| 选项 | 用途 |
|---|---|
| `./install.sh` | 安装采集服务、浮窗和终端仪表盘。 |
| `--with-mcp` | 加装使用标准输入输出的 MCP 服务 `~/.local/bin/ai-quota-mcp`。 |
| `--with-skill` | 将 Agent Skill 安装到 `~/.agents/skills/mac-ai-quota-widget`，可用 `--skill-dir DIR` 指定其他目录。 |
| `--all` | 安装基础组件、MCP 和 Agent Skill。以下两个插件需单独选装。 |
| `--with-ao-bridge` | 加装路由桥接插件，使用本地模型池配置。 |
| `--with-reset-radar` | 加装重置雷达，显示重置预告和倒计时。 |
| `--dry-run` | 预览安装步骤，不改动系统。 |

```bash
# 移除 LaunchAgent、AIQuotaHUD.app、MCP 和符号链接，保留本地数据
./uninstall.sh

# 同时清除 ~/.config/ai-quota-hud/ 中的配置和快照
./uninstall.sh --purge-config
```

`--purge-config` 只额外清理上述目录。自定义图标、周期配色和布局偏好保存在本机其他位置。

</details>

## 支持渠道

采集服务会检测本机登录状态和命令行工具（CLI）。七个插件覆盖八个渠道，其中 Antigravity 在一张卡片上分别显示 Gemini 和 Claude 的余量。
具体周期以服务返回的数据为准。

| 采集插件 | 连接方式 | 额度与重置时间 |
|---|---|---|
| Codex | `~/.codex/auth.json` | 通常为 5 小时和周额度，也能识别日或月额度 |
| Claude Code | 在 Claude Code 中通过 OAuth 登录的 Claude.ai Pro、Max 或 Team 账号 | Anthropic 原生 5 小时和周（`7d`）额度 |
| Antigravity | 通过 `$AGY_BIN`、`PATH` 或 `~/.local/bin/agy` 查找 `agy` | Gemini 和 Claude 各自的 5 小时和周额度 |
| Kimi | `~/.kimi/credentials/kimi-code.json`，支持自动续期 | 共享月总额、周、日和 5 小时余量及重置时间 |
| 阿里云百炼（Token Plan） | 通过 `$BL_BIN`、`PATH` 或 `~/.local/bin/bl` 查找 `bl` | 月、周和 5 小时余量百分比，有积分时一并显示 |
| MiniMax | `$MINIMAX_CODING_API_KEY`、`~/.config/ai-quota-hud/minimax.json` 或 `~/.kimi/config.toml` | 周和 5 小时额度及重置时间 |
| WorkBuddy | 从菜单栏或工具箱打开内置登录页（WKWebView） | 每月剩余积分、总积分和重置日 |

- **Claude Code**：检测到本机账号后才显示原生 `claude-code` 卡片。FuelBar 仅读取已有登录信息，不续期或改写凭据。
  看到「需重登」时，请在 Claude Code 中重新登录。重置雷达只在这张卡上显示 `@ClaudeDevs` 的公告。
  Antigravity 的 `agy-claude` 额度独立计算。
- **Antigravity**：已登记的默认账号或有令牌文件的隔离账号若遇到临时的 `auth_blocked`，采集服务会在剩余超时时间内稍等片刻，原地重试一次。
  仍受阻才提示「需重登」。`daemon.log` 只记录脱敏原因码 `browser_blocked` 或 `cli_keyword:<关键词>`。
- **WorkBuddy**：点「同步登录态」后，浮窗默认最多等待 `15s`，让后台采集释放锁。若仍在刷新，按提示稍后重试即可。
  连续遇到锁冲突时，浮窗会保留上次已验证的会话供回滚。后续验证失败时，只有待验证会话尚未被其他登录替换，浮窗才会尝试恢复原会话。

<details>
<summary>Kimi 与 Kimi Code 如何共用月额度</summary>

月余量取自 `/coding/v1/usages` 的 `usages.limit_month_total`，按 `(1 - used_ratio) × 100%` 计算。
月重置时间只取该项的 `reset_time`，缺失或无效时留空。总量已包含 `limit_month_code`，这项明细不会重复扣减，也不参与最低余量比较。

共享月总额无效或只有 Code 分项时，其他有效周期照常显示，不用历史月值或网页编程额度补缺。两个字段都缺失时，仍可使用同一次响应中的旧版月额度。
整次采集失败时，保留上次读数的时间并标记异常。

周和 5 小时重置时间一致也无法证明快照属于当前账号。
采集服务已停用 `kimi-monthly-source.json`，不再读取该文件和它指向的文件，原件均保留。
过去依赖这些文件的用户，要等接口返回有效月额度后才能看到月余量。

</details>

## 界面与定制

### 读懂余量环

先看环下方的数字。假设 Codex 月余量为 76%、周余量为 38%、5 小时余量为 92%，胶囊就会显示 **周 38%** 和周重置时间。
余量相同时取声明顺序靠前的周期，重置时间未知时留空。

- **周期**：展开浮窗后，每个周期都有独立仪表。胶囊用圆弧和标签的颜色区分周期，月为紫色，周为蓝色，日为青色，小时窗口（如 `5h`）为玫红色，其他周期为灰色。
- **环序**：已知周期（`month`、`week`、`day`、`<N>h`）从外到内由长到短排列，自定义周期保留声明位置。
  每个渠道最多显示三环，优先保留月、周和余量最低的周期。
- **预警**：百分比、悬停卡上的圆点和 `+N` 共用预警色。余量至少 50% 为绿色，20% 至不足 50% 为橙色，大于 0 且不足 20% 为红色。
  自定义周期配色不会改变预警色和阈值。
- **用尽与缺测**：空轨道配 `0%` 表示用尽，虚线配 `—` 表示没有读数。小于 0.1% 的正值显示为 `<0.1%`。
- **悬停明细**：查看全部周期的余量、预警圆点、本地重置时间（`MM-dd HH:mm`）、可用积分、过期标记和异常说明。
  悬停卡的周期标签默认灰色，自定义配色后即使指针不动也会实时更新。
- **超出七个渠道**：胶囊按已保存的卡片顺序保留前六个，末位用 `+N` 汇总其余渠道，颜色取决于其中最低的余量。悬停可逐个查看最低余量及对应重置时间。
- **原地刷新**：刷新时胶囊保持折叠，按钮旋转，重复点击不会再次发起请求。暂停自动采集后仍可手动刷新，刷新结束后继续暂停。

### 周期配色、布局与图标

在「采集设置」中可将胶囊缩放到 80% 至 250%，默认 115%，实际上限随屏幕宽度变化。

<p align="center">
<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/assets/zh-Hans/settings-dark.png">
  <img src="docs/assets/zh-Hans/settings-light.png" width="464" alt="采集通道、外部胶囊尺寸和周期配色">
</picture>
</p>

- **周期配色**：可为所有已声明的周期设置全局颜色，包括插件自定义周期。超过四项时可滚动查看。
  展开「按渠道单独覆盖」（已改 X/Y），还能为 Gemini 和 Claude 分别设色。优先使用渠道配色，其次是全局配色，最后是内置自适应颜色。
- **还原配色**：可撤销单个周期的修改、点「还原渠道」或「全部还原」。配色文件损坏时，「全部还原」也能恢复编辑。配色立即生效，无需点「保存采集设置」。
  应用会原子替换独立的 `~/Library/Application Support/AIQuotaHUD/period-colors.json`（目录 `0700`，文件 `0600`）。
- **编辑布局**：选择二列或三列，点「新建组」并命名。拖动卡片即可排序或跨组移动，蓝线标出插入位置。「完成」在本机保存，「撤销」回退一步，「取消」放弃本次编辑。
  窄屏暂用二列。
- **渠道图标**：在「采集设置 → 渠道设置」点击图标，选择不超过 5 MiB、长边不超过 4096 像素的本地 PNG 或 JPEG。修改仅在本机即时生效。
  Gemini 和 Claude 可分别换图，点还原按钮只恢复所选渠道的插件默认图标。

### 热插拔语言包

右键点击浮窗选择「语言」，或在终端按 `s` 再按 `g`。
两端默认跟随系统，共享 `~/.config/ai-quota-hud/ui-preferences.json` 中的选择。
有效的 `AI_QUOTA_LANG` 优先级更高，例如 `AI_QUOTA_LANG=en ai-quota-tui` 只让本次启动的终端使用英文。

<p align="center">
<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/assets/zh-Hans/languages-dark.png">
  <img src="docs/assets/zh-Hans/languages-light.png" width="1100" alt="同一份快照在英文与简体中文界面中的显示效果">
</picture>
</p>

下面用最小语言包添加日语。如已有 `ja.json`，请先备份。

```bash
mkdir -p ~/.config/ai-quota-hud/locales
cat > ~/.config/ai-quota-hud/locales/ja.json <<'JSON'
{"version": 1, "code": "ja", "display_name": "日本語", "match_prefixes": ["ja"], "fallback": "en", "messages": {"当前显示": "表示中", "当前显示  {0}": "表示中  {0}"}}
JSON
```

选择「日本語」后，「当前显示」会变成「表示中」，`{0}` 保留账号名。示例未翻译的「设为显示」会回退到英文「Show in HUD」。
运行时可直接增删改语言包，无需重新编译或重启。

## 多账号管理

Codex 和 Antigravity 按账号分目录保存 OAuth 登录资料，独立采集每个账号的余量。切号只改变胶囊和首页的显示，命令行仍使用原来的默认账号。
无需安装路由插件。

<p align="center">
<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/assets/zh-Hans/accounts-dark.png">
  <img src="docs/assets/zh-Hans/accounts-light.png" width="472" alt="两个独立的 Codex 账号与网页登录、终端登录选项">
</picture>
</p>

1. **添加账号**：在「账号管理」点「+ 登录账号」，选择「网页登录」或「终端登录」。已有配置目录也可以通过高级导入添加。
2. **浮窗切号**：「当前显示」标出正在展示的账号。点另一行的「设为显示」，或用悬停卡上的箭头（`‹ 1/2 ›`）切换。
3. **终端切号**：根据可读的账号前缀识别账号。按 `,` 或 `.` 切换首个可切号渠道。
   要切换其他渠道，按 `a`，用 `[` 或 `]` 选渠道，再用上下箭头选账号，按 `Enter` 确认。

## 采集设置与本地代理

采集服务在两轮采集之间重新读取 `~/.config/ai-quota-hud/daemon-config.json`。
修改采集通道（`polling_lanes`）、服务商分配（`provider_lanes`）、代理（`proxy`）、超时或重试次数后，无需重启 LaunchAgent。

### 分渠道本地代理守卫

每个服务商都有独立的代理开关和端口，默认关闭，沿用系统网络设置。
开启后，采集服务通过 `127.0.0.1:<port>` 建立 HTTP `CONNECT` 隧道，并为命令行工具设置同一代理。

**端口不通时，采集服务跳过使用该端口的服务商，保留上次读数，绝不回退到直连。** 使用其他端口的服务商照常刷新。

- **浮窗**：右键点击菜单栏图标，打开「采集设置 → 渠道设置 → 本地代理」。各服务商之间用分隔线区分。
  手动输入端口，或点「读取系统代理」把 macOS 本地 HTTP 或 HTTPS 代理端口填入草稿，开关状态保持不变。打开所需开关后点「保存采集设置」。
  即使浮窗失去焦点，已开启的开关也保持亮蓝色。
- **终端**：按 `s` 选中服务商的代理行，输入端口或按 `p` 读取系统端口。按 `Enter` 保存，再按空格或 `l` 切换开关。
  移到其他行或退出会丢弃未确认的端口。
- **配置文件**：将下面的配置合并到 `daemon-config.json`，保留其他设置。
  端口须为 1 至 65535 的整数，省略时默认使用 `7890`。

```json
{
  "proxy": {"codex": {"enabled": true, "port": 7892}}
}
```

如果代理软件把不同端口映射到不同地区的固定出口 IP，可以让 Codex 使用 `7892`，让 `claude-code` 使用 `7893`。
同一服务商的所有账号和渠道共用端口，包括 Antigravity 的两栏。重置雷达不使用账号凭据，没有代理开关。

### 自定义采集通道与超时预算

| 服务商 | 默认通道 | 采集间隔 | 超时 | 重试次数 |
|---|---|---|---|---|
| Antigravity | `slow` | 10 分钟（600 秒） | 75 秒 | 1 |
| Codex | `fast` | 5 分钟（300 秒） | 30 秒 | 1 |
| 百炼 | `fast` | 5 分钟（300 秒） | 30 秒 | 0 |
| 其他内置服务商 | `fast` | 5 分钟（300 秒） | 15 秒 | 0 |

间隔可设为 1–120 分钟（60–7200 秒），超时为 5–180 秒，重试为 0–3 次。
浮窗手动刷新时，根据当前配置动态计算截止时间，范围为 `90s–360s`，计算公式为 `clamp(max(timeout × (retries + 1)) + 30s, 90s, 360s)`。

- **管理通道**：在「采集设置」点「+ 新增通道」。
  点铅笔图标改名（1–24 个可打印字符）或选用预设间隔（1、5、10、20、60 分钟），用 `−` 和 `+` 微调。
- **删除通道**：空闲通道可直接从草稿中删除。删除使用中的通道时，先在「改派至」选择目标，再点「确认删除」。至少保留一条通道。
- **分配服务商**：在「渠道设置」为服务商选择「通道」，再点「保存采集设置」。
  每个 `provider_id` 对应一个 `lane.id`，因此 Antigravity 的 Gemini 和 Claude 共用一个采集计划。
  「恢复采集默认值」先修改草稿，保存后恢复快慢两条通道并关闭全部代理守卫。
- **终端**：按 `s` 调整间隔、超时和重试次数，在通道行按 `l` 或空格轮换已有通道。新增、改名和删除通道请使用浮窗。
- **命令行**：`config get` 列出有效配置、文件路径和通道 ID。
  用 `--lane PROVIDER=LANE_ID` 分配已有通道，可指定插件 ID 或别名（`agy`、`bailian`、`codebuddy`、`kimi-code`）。
  `--fast-interval` 和 `--slow-interval` 需要对应的 `fast` 和 `slow` 通道存在。

```bash
ai-quota-daemon config get
ai-quota-daemon config set --fast-interval 240 --slow-interval 600 \
    --timeout antigravity=50 --retry kimi=2 --lane bailian=slow
```

运行 `ai-quota-daemon config reset` 可恢复默认通道并关闭全部代理守卫。

`ai-quota-daemon refresh-now --lock-timeout SEC` 设置等待刷新锁的秒数，范围为 `0..30`。
命令行默认 `0`，遇到锁冲突立即返回。
要复现浮窗同步 WorkBuddy 的行为，可运行 `ai-quota-daemon refresh-now --provider workbuddy --lock-timeout 15 --json`。

三端共用 `daemon-config.json.lock` 文件锁，原子写入时保留未知字段，遇到损坏的 JSON 不会覆盖。
快慢通道存在时，仍会输出兼容字段 `fast_interval_sec` 和 `slow_interval_sec`。

## 可选插件

### 重置雷达与重置前 24 小时升档

首次安装可运行 `./install.sh --with-reset-radar`。
已在使用 FuelBar 时，在仓库根目录运行 `./plugins/reset-radar/install.sh` 即可单独加装。浮窗和终端无需重启。

- **常规重置**：展开浮窗，在仪表下方查看 `2d14h`、`42m` 等倒计时。终端显示在余量百分比右侧。尚未启用的 5 小时窗口显示「待激活」。
- **重置预告**：进入最后 24 小时后，卡片顶栏的 ⚡ 倒计时优先采用计划时间 `scheduledAt`，缺失时采用估算截止时间 `estimatedWindowEnd`。
  若预告发布时或之后已全量重置（`latestResetAt >= publishedAt`），雷达自动撤下预告。
  `banked` 卡片只提醒兑换截止时间，不触发升档。
- **数据来源**：雷达从 `reset-tracker.com/api/v1/status.json`、`reset-tracker.com/feed.xml` 和 `theresetwars.com/api/resets.json` 读取公开公告，默认写入 `~/.config/ai-quota-hud/reset-radar.json`（权限 `0600`）。
- **恢复常规模式**：连续 15 分钟没有更新，界面和路由自动恢复常规模式。
  运行 `./plugins/reset-radar/install.sh --uninstall` 可移除插件及其文件，无需重启。

在 [AO 路由桥接插件](#ao-多角色路由桥接)中开启配速后，系统会在周额度、月额度或预告的全量重置前 24 小时内，优先把新任务分给符合条件的账号。
仅有日额度或 5 小时额度重置时不会升档。

账号总余量、对应的周或月余量以及适用的[滚动周预算](#纯月包配速)余量都须高于 5%。如有 5 小时窗口，还需至少剩余 20%。

桥接插件优先选用同一账号已授权且可用的旗舰模型，没有合适的旗舰时保留当前模型。两种情况都使用模型支持的最高思考档。

### AO 多角色路由桥接

运行 `./install.sh --with-ao-bridge`，将 Agent Orchestrator（AO）接入本地模型池。
**Worker**、**Researcher**、**Planner** 和 **Reviewer** 各有独立的模型池，其中 Researcher 使用顶级推理模型。

<p align="center">
<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/assets/zh-Hans/routing-dark.png">
  <img src="docs/assets/zh-Hans/routing-light.png" width="400" alt="四角色、两个 GPT Pro 账号与已耗尽的滚动周预算">
</picture>
</p>

- **看懂候选卡**：第一行显示模型、思考档位、开启时的 `fast` 标记和实时得分。第二行显示彩色渠道图标、可读的完整账号前缀和余量。
  自动路由只有一个账号时，浮窗可用服务商名称代替原始标识，仍保留别名、组织、明确绑定的账号和多账号标签。
- **比较多个账号**：同一模型有多个可用账号时，一条自动配置可以对应多个候选，图中的两行 GPT Pro 就是分别计分的。
  D’Hondt 加权轮转会考虑近期派单和运行中的任务，先选服务商和账号，再选模型。
- **关联账号**：用随包的 [`ao-pool.py accounts link` 和 `accounts unlink`](plugins/ao-bridge/README.md) 建立或解除关联。
  桥接插件核验两端身份，确保执行账号与额度账号一一对应。未关联的默认账号仍可展示匿名单账号的真实读数，状态保持未关联。

#### 纯月包配速

对于没有原生周额度的月包（如 WorkBuddy 和部分百炼 Token Plan），开启配速和渠道保护后，AO 同时跟踪整月用量、滚动一周的预算（月总额的 25%）和短期预算（月总额的 8%）。
未安装[重置雷达](#重置雷达与重置前-24-小时升档)也能使用。

短期预算只剩 5% 或更少时，AO 优先选其他账号。如果所有候选余量都低，仍可回退使用该账号。滚动周预算耗尽后则不能回退。
因此截图中的 WorkBuddy 还有 67% 的月积分，却已标为 `exhausted`（已耗尽）。

#### 刷新目录与保存模型池

在浮窗的路由详情中点「配置池」。终端按 `/` 轮换角色池，按 `m` 编辑，用 `[` 或 `]` 切换角色。

- **浏览模型**：`GET /v1/pools` 在后台加载目录，等待期间可继续使用已有模型。
  对于 `codebuddy-cli`，桥接插件从本机命令行工具获取模型列表，超时为 `8s`，成功结果缓存 `300s`。
- **刷新目录**：点击后，浮窗会主动获取已启用渠道的最新模型列表，保留未保存的草稿，不改写第三方 CLI 配置或模型池文件。
  此操作需要桥接支持 `POST /v1/pools/refresh-catalog`。
  随包桥接尚未提供该接口，浮窗会提示当前桥接不支持刷新模型目录，仍会在后台自动获取目录。
- **保存模型池**：浮窗和终端对 `POST /v1/pools/update` 的请求超时均为 `25s`。无法核验预览或配置来源确实不一致时，会停止保存。
  预览错误（`rotation.error`）、快照过期或不可用（`snapshot_stale`、`snapshot_unavailable`）和请求超时各有提示。
- **重试前先核对**：若出现 `503 POOL_REFRESH_TIMEOUT`，配置可能已写入，只是预览刷新超时。请先重新打开模型池核对。

`GET /v1/snapshot` 在预览生成后记录文件时间戳，按内容和版本跳过重复的缓存写入，避免自身写入引起反复重建。
从外部修改 `account-links.json` 仍会立即让缓存失效。

## 可扩展工具箱与 MCP

- **原生工具**：`native` 生成双重认证（2FA）所需的动态口令（TOTP），支持二维码或密钥导入，也可连接 WorkBuddy、打开采集设置。
- **网页**：`web_url` 嵌入网页，可选配服务健康检查（`healthUrl`）和自动启动命令（`startCmd`）。
- **本地网页应用**：`web_bundle` 通过 `aihud-bundle://` 运行本地 HTML 和 JavaScript，用 `window.AIHUD` 同步主题、访问剪贴板。
- **脚本卡片**：`command` 将脚本输出的 `CommandCardPayload` JSON 渲染为原生指标卡、进度条、状态标签和按钮。

### 用 MCP 和 Agent Skill 添加工具

运行 `./install.sh --with-mcp --with-skill` 安装模型上下文协议（MCP）服务和 Agent Skill。服务提供八个工具。

| 任务 | 工具 |
|---|---|
| 查询或刷新额度 | `quota_status`、`quota_refresh` |
| 列出工具、生成模板和试运行 | `toolbox_list`、`toolbox_scaffold`、`toolbox_validate` |
| 管理工具 | `toolbox_add`、`toolbox_update`、`toolbox_remove` |

可以试着让编程助手制作一张展示本机 Docker 容器状态的卡片，验证后添加到工具箱。

<details>
<summary>MCP 客户端配置</summary>

用 `./install.sh --with-mcp` 或 `bash mcp/install.sh` 安装服务。
若客户端不展开 `~`，请使用安装脚本输出的绝对路径。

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
command = "$HOME/.local/bin/ai-quota-mcp" # 请替换为 bash mcp/install.sh 打印的本机绝对路径
```

</details>

## 架构与扩展

锁屏时，采集服务暂停自动采集。采集失败时，可保留上次读数并标记过期。SwiftUI 浮窗、Rich 终端仪表盘和 MCP 服务共用一份本地快照。
路由桥在线时，首页可显示独立的路由卡片，不占用胶囊位置。

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/assets/zh-Hans/architecture-dark.png">
  <source media="(prefers-color-scheme: light)" srcset="docs/assets/zh-Hans/architecture-light.png">
  <img src="docs/assets/zh-Hans/architecture-light.png" alt="FuelBar 的七个内置插件经分渠道代理守卫和采集服务生成本地快照，浮窗、终端和 MCP 共用读数。重置雷达与路由桥可选装。">
</picture>

### 添加采集插件

将经过审查的 Python 模块直接放入 [providers 包](daemon/ai_quota_daemon/providers/)，采集服务会在启动时发现它。
插件以采集服务的权限运行，请只安装可信代码。

为每个渠道声明名称、有序周期和默认图标。采集服务把这些定义写入快照的 `provider_registry`，浮窗和终端据此展示，MCP 也能识别自定义周期。
各端升级后，新增模块只需重启采集服务并刷新，无需重新编译浮窗。

要支持[本地代理守卫](#分渠道本地代理守卫)，插件必须显式接收并使用 `proxy_route`。开启守卫后，采集服务会跳过未声明该参数的旧插件，保留上次读数。

### 扩展文档

| 文档 | 内容 |
|---|---|
| [重置雷达](plugins/reset-radar/README.md) | 公告来源、倒计时和升档条件 |
| [AO 路由桥](plugins/ao-bridge/README.md) | 模型池、账号轮转与配速预览 |
| [MCP 服务](mcp/README.md) | 基于 Python 标准库的零依赖 JSON-RPC 2.0 服务 |
| [Agent Skill](skills/mac-ai-quota-widget/SKILL.md) · [工具开发](skills/mac-ai-quota-widget/references/tool-development.md) | `CommandCardPayload`、`window.AIHUD` 和模板 |
| [贡献指南](CONTRIBUTING.md) · [双渠道示例](daemon/tests/fixtures/orbit.py) · [开发入口](docs/README.md) | 新增采集插件、可选插件和工具箱模板 |

## 快捷键

<details>
<summary>菜单栏与终端操作</summary>

单击菜单栏图标切换浮窗显隐，应用会记住显隐状态和位置。
右键点击图标或卡片，可以立即并发刷新并逐项查看结果、暂停或恢复自动采集、打开工具箱、2FA 或采集设置、连接 WorkBuddy、启动终端仪表盘，也可以让浮窗贴靠菜单栏下方、切换桌面层或始终置顶。

| 终端场景 | 操作 |
|---|---|
| 启动 | `ai-quota-tui` 打开实时面板。`--once` 输出一帧，`--compact` 启用紧凑视图。 |
| 首页 | `r` 重载快照，`R` 探测全部渠道，`p` 暂停或恢复自动采集，`v` 切换视图，`q` 或 `Esc` 退出。 |
| 账号与路由 | `,` / `.` 切换账号，`a` 打开账号详情。桥接启用后，`Tab` / `[` / `]` 切换面板或模型池，`/` 轮换角色，`m` 打开编辑器。 |
| 设置 | `s` 打开设置，`g` 切换语言。用 `↑` / `↓` 或 `j` / `k` 选行，用 `-` / `+` 或 `[` / `]` 调整，按 `s` 或 `Esc` 返回。 |
| 设置行 | `l` 或空格切换通道或代理开关。`r` 恢复默认值。`0` 在代理行输入数字，在其他行恢复默认值。 |

</details>

## 隐私与安全

- **网络**：采集时会访问对应服务，可选插件、网页和脚本也可能联网。FuelBar 不发送遥测数据。
- **存储**：快照、采集配置和会话以原子方式写入 `~/.config/ai-quota-hud/`，目录权限为 `0700`，文件权限为 `0600`。
- **钥匙串**：TOTP 密钥存入 macOS 钥匙串，当前会话在内存中缓存密钥，减少授权弹窗。
- **隔离**：错误日志自动隐藏凭据。`web_bundle` 页面通过 `aihud-bundle://` 只能访问自身目录内的文件。

## 支持与许可

欢迎[提交问题](https://github.com/leo-good-staff/FuelBar/issues/new)，说明希望支持的服务和额度周期，也可以按[语言包说明](#热插拔语言包)提交 `locales/<code>.json`。

浮窗和菜单栏的右键菜单、工具箱以及终端（按 `s` 再按大写 `G`）都能打开 [GitHub 仓库](https://github.com/leo-good-staff/FuelBar)。
是否点 Star 由你决定。

FuelBar 采用 [MIT 许可协议](LICENSE)。
