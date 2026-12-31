# reset-radar 可选插件

独立读取 `quota-snapshot.json` v2，生成 `${AI_QUOTA_HOME:-~/.config/ai-quota-hud}/reset-radar.json`。核心采集器无需修改，未安装或卸载后不影响原有仪表盘。

需要 macOS、Python 3.11+。运行只使用 Python 标准库。

```bash
./install.sh --dry-run
./install.sh --no-launchd
./install.sh
~/.local/bin/ai-quota-reset-radar once --offline --json
./install.sh --uninstall
```

顶层安装器使用 `bash code/install.sh --with-reset-radar` 显式启用；`--all` 不包含本插件。

## 数据与节拍

- `run` 每 30 秒检查本地快照，每 900 秒条件拉取外部源，并至少每 300 秒刷新侧车有效期。
- `once --offline --json` 不访问网络，只根据本地快照生成侧车并输出实际写入的内容。仍有效的外部事件只保留在私有缓存里。
- 周窗和月窗可投影到 `ao_surge.quota_buckets`；`5h`、日窗及其他不超过 1440 分钟的窗口仅供卡片倒计时。
- 雷达读取三个外部源，分别是 [重置动态 RSS](https://reset-tracker.com/feed.xml)、[官方状态接口](https://reset-tracker.com/api/v1/status.json) 和 [Reset Wars 重置记录](https://theresetwars.com/api/resets.json)。状态接口与 RSS 使用同一主机，无需扩展白名单。
- 卡片优先按预告中的精确时刻 `scheduledAt` 倒计时。该值缺失或无效时，改用估算截止时刻 `estimatedWindowEnd`。两者都写入 `ao_surge.providers`，供路由在最后 24 小时判断是否冲刺。
- 两个目标均为空或缺省时，只有带时区且已经生效的发布时间才会触发“⚡ 即将重置”。此时 `advance_notice_tbd` 的 `target_at` 为 `null`，`until_at` 为发布后 36 小时的展示截止点，不能用来倒计时。定时预告优先。无效或已过期的目标不会转为时间待定。
- 若无时刻预告的发布时间或非发卡重置时间领先本机不超过 5 分钟，雷达保留其他有效事件，跳过本轮状态接口的缓存验证头，下次按原节拍重读正文。
- 同一渠道在预告发布时或之后已全量重置，雷达就撤下该预告。即使 RSS 暂时不可用，状态接口中的最新重置记录也可撤下旧预告。重置后发布的新预告可再次生效。状态接口的预告缺少有效发布时间时，重置后 6 小时内暂不采用。
- 已发生的全量重置仅提示 6 小时。`banked` 重置卡只显示未来兑换截止时间，发卡不会撤下全量重置预告，也不会触发自动冲刺。
- 外部源仅使用 HTTPS 白名单主机，禁用环境代理、跨域及 HTTP 重定向。单源单调时钟总限时 8 秒，正文上限 512 KiB，失败时保留本地结果。

## 公告详情与文件边界

- `reset-radar.json` 仍使用 `schema_version: 1`。每个渠道的 `official_event` 只展示选中事件的详情，缺失或无效的字段逐项省略。可选的 `published_at` 必须来自事件自身的带时区发布时间，且不晚于当前时钟。所有输出时刻统一为 UTC 秒级格式。详情不写入账号和 `ao_surge`。
- 只有官方状态接口的两类预告可以附带 `summary` 和 `url`。雷达清除控制符、格式字符及独立提及，含邮箱、网址或敏感信息的摘要整段舍弃，其余最多保留 160 个 Unicode 标量。两份文件均不保存原帖对象或独立作者字段。
- 链接优先使用本条预告的来源，缺失或不安全时只回退到同一产品的页面。仅允许 `reset-tracker.com`、`theresetwars.com`、`x.com`、`twitter.com` 四个精确主机的 HTTPS 链接，移除查询串和片段，拒绝用户信息、端口、异常编码和敏感路径。雷达不会按这些链接发起请求。
- 私有文件 `reset-radar-state.json` 只在 `external_events` 缓存清洗后的摘要和链接，最多保留 256 条事件。`http_cache` 的核销记录不保存这两项。三源解析缓存升至第 5 版，缺版或第 1–4 版下次在线抓取时不发送旧验证头。收到有效的 `304` 时只恢复同源事件，重新检查详情和有效期。
- 两份文件均以 `0600` 原子写入，拒绝软链，每份按紧凑的 ASCII 转义 JSON 计，最多 256 KiB。私有状态超限时先移除摘要和链接，保留核销所需的发布时间，再按优先级裁剪事件。
- 公开侧车超限时，从所有官方事件移除上述三个展示字段并重试一次。仍超限时保留原文件和原有效期，首次写入则不创建文件。标准错误输出 `public_sidecar_too_large`，不记录正文或链接。`once` 以状态码 1 退出，标准输出为空。`run` 释放本轮写锁，30 秒后继续，不额外抓取。

## 文件与卸载

安装文件位于 `~/.local/share/ai-quota-reset-radar/`，命令软链为 `~/.local/bin/ai-quota-reset-radar`，LaunchAgent 为 `tech.luban.ai-quota-reset-radar`。错误日志 `radar.err.log` 保留末尾且不超过 512 KiB。

`--uninstall` 先退出 LaunchAgent 并核实任务已卸载，再根据锁内 PID 与 `ps` 命令确认写进程身份，发送 `SIGTERM` 并按 5 秒单调截止等待退出，最后删除安装目录、软链、plist、`reset-radar.json`、`reset-radar-state.json` 和 `reset-radar.lock`。服务仍加载或写进程未退出时停止卸载并保留文件。非本插件管理或为软链的 plist 不会被覆盖。

独立测试：

```bash
python3 -m pytest code/plugins/reset-radar/tests/ -q
bash -n code/install.sh code/plugins/reset-radar/install.sh
```
