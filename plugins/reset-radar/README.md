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
- `once --offline --json` 不访问网络，只根据本地快照和标准输出当前侧车内容。
- 周窗和月窗可投影到 `ao_surge.quota_buckets`；`5h`、日窗及其他不超过 1440 分钟的窗口仅供卡片倒计时。
- 除 RSS 和 JSON 外，雷达还读取 `reset-tracker.com/` 首页的 `upcoming-reset` 官方预告。卡片优先按精确时刻倒计时，未公布具体时间时用站点给出的估算截止时刻。两者都写入 `ao_surge.providers`，供路由在最后 24 小时判断是否冲刺。
- 同一渠道在预告发布时或之后已重置，雷达就撤下该预告。重置后发布的新预告可再次生效。首页预告缺少有效发布时间时，重置后 6 小时内暂不采用。已发生的重置仅提示 6 小时，`banked` 重置卡只显示未来兑换截止，不触发自动冲刺。
- 外部源仅使用 HTTPS 白名单主机，禁用环境代理、跨域及 HTTP 重定向。单源单调时钟总限时 8 秒，正文上限 512 KiB，失败时保留本地结果。
- 侧车和私有状态文件以 `0600` 原子写入并拒绝软链。读取上限 256 KiB，所有输出时刻统一为 UTC 秒级格式。

## 文件与卸载

安装文件位于 `~/.local/share/ai-quota-reset-radar/`，命令软链为 `~/.local/bin/ai-quota-reset-radar`，LaunchAgent 为 `tech.luban.ai-quota-reset-radar`。错误日志 `radar.err.log` 保留末尾且不超过 512 KiB。

`--uninstall` 先退出 LaunchAgent 并核实任务已卸载，再根据锁内 PID 与 `ps` 命令确认写进程身份，发送 `SIGTERM` 并按 5 秒单调截止等待退出，最后删除安装目录、软链、plist、`reset-radar.json`、`reset-radar-state.json` 和 `reset-radar.lock`。服务仍加载或写进程未退出时停止卸载并保留文件。非本插件管理或为软链的 plist 不会被覆盖。

独立测试：

```bash
python3 -m pytest code/plugins/reset-radar/tests/ -q
bash -n code/install.sh code/plugins/reset-radar/install.sh
```
