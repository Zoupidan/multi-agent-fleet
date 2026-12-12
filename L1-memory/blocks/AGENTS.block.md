<!-- multi-agent-fleet:l1 v1 begin -->
## 本机约定（按实测环境填）

- 站立文件只能用文件工具（`muse.read` / `muse.write` / `muse.edit`）写；shell 重定向会被拦（EPERM），不要重试。
- 定时任务只能用 `cron` 工具建，最小 1 分钟；`cron.d/` 是只读投影，往里写文件不生效。
- 钩子用 `hooks.add` 建，建出来是 disabled：`hooks.dry_run` → `hooks.enable` 才跑。
- 需要秒级轮询就写钩子（`poll_interval_secs`），不要试图用 cron。
- 交付文件给绝对路径；命令输出原样贴，不改写。
<!-- multi-agent-fleet:l1 v1 end -->
