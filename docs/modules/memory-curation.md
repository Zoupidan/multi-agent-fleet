# 沉淀记忆整理与防腐烂（Context Rot）

## 为什么需要它

Muse 的站立文件（`SOUL/IDENTITY/USER/AGENTS/MEMORY/PROACTIVE_PREFERENCES…`）**每一轮对话都注入上下文**。它们不是普通笔记：写得越长越不免费，过期事实比没有更危险。

上下文记忆腐烂通常长这样：

- **膨胀**：MEMORY.md / AGENTS.md 从几 KB 长到十几 KB，里面混着三个月前的工具名、已删除的 cron、已完成项目的流水账。
- **重复**：同一规则在 SOUL、AGENTS、MEMORY 各写一遍，措辞略不同；每日笔记批量抽出的同一事实重复出现。
- **过期**：旧工具 `media.generate_image` 已下线仍被当现行；旧版提示词文件被取代但仍被引用；已取消的自动任务仍写着要执行。
- **污染/无来源**：推测写成实测，单次观察写成永久规则，过期版本覆盖新版本。
- **只增不减**：新事实不断沉淀进去，却从不归档旧细节，最终每轮 token 成本上升、模型抓不住重点。

## 项目里原来有什么（审查结论）

截至 2026-12-20 整理前：

- **有规范、没有工具**：`L1-memory/memory-system.md` 写了分层记忆理念与“后台系统定期把每日笔记蒸馏进 MEMORY.md”；`L1-memory/INSTALL.md` 只要求“每月手动做一次记忆审计”，没有可执行脚本、没有预算检查、没有备份/并发保护、没有可重复的蒸馏/回写流程。
- **平台自带后台记忆**（实测存在，不是本仓库代码）：VM 的 `MEMORY.md` 由平台后台合并更新；`memory/YYYY-MM-DD.md` 是平台写的每日笔记，条目带 `[fact|medium]` 与 `claim:`；`dreams/alignment/derived/ALIGNMENT_SYNTHESIS.md` 是夜间反思。`POST /memory/consolidate` 手动调用实测返回 `accepted:false`（只随平台自维护运行），所以**不能靠调用它来做整理**。
- `proto/docs` 只在协议方法表里列了 `memory.search/get/consolidate/reindex`，没有本地的整理实现。

结论：**缺一个确定的、可审计、可回滚的沉淀整理/防腐烂工具**，本次补上了 `fleet.tune` 的 `memory` 流水线（见 [tune.md](tune.md)）。

## 流水线

```text
协议只读快照 snapshot ──► 体检 audit ──► 候选蒸馏 distill ──► 人工/Agent 审阅 ──► 安全回写 apply ──► 回读校验 + ledger
   (standing + memory/*.md)   (膨胀/重复/过期)    (proposal JSON/MD)      (pick/exclude/replacement)    (备份/并发检测/归档)
```

### 1. 快照：先看清楚再动

`python -m fleet tune memory snapshot` 只读拉取站立文件与 `memory/**/*.md` 到 `state/memory/snapshots/<UTC>/`，落 `manifest.json`。快照之后所有 audit/distill 都可在本地离线重跑，不碰远端；也是写回时并发检测的基线来源。

### 2. 体检：把腐烂变成可度量信号

`audit` 输出问题清单（`severity/code/file/message/evidence`）与预算占用，核心信号：

| 信号 | 含义 | 建议动作 |
|---|---|---|
| `BUDGET_FILE_WARN/HARD`、`BUDGET_TOTAL_WARN/HARD` | 站立文件/单文件超过字节预算 | 把已完结项目细节下沉到 `memory/topics/` 或工作区文档，在 MEMORY 的 `Detail Files` 只留索引 |
| `DUPLICATE_LINE` / `NEAR_DUPLICATE_LINE` | 跨文件或同文件重复/近重复 | 保留一处权威表述，其余删掉或改成引用 |
| `STALE_REFERENCE` | 现行工具/引用已更名（如旧 `media.generate_image`） | 更新为现行名；若只是历史说明，在行内注明“已作废/旧版/取代”等警告语境即可豁免 |
| `LONG_LINE` | 单行 >500 字符，细节密度过高 | 拆成要点或下沉 Detail Files，只在 MEMORY 留一句结论 + 路径 |
| 旧每日笔记 | 超过 14 天的原始笔记 | 确认已沉淀的条目后归档；不要把所有流水账塞进 MEMORY |

### 3. 蒸馏：从每日笔记提出候选，而不是自动写入

`distill` 是**确定性**的：解析每日笔记里的结构化条目（`[fact|medium]` 等）、保留 claim/日期/来源，按持久信号筛选普通 bullet，再与 `MEMORY.md`、历史 ledger、同批候选去重，长条目标 `suggest_detail`。输出是待审 proposal，不是真相。

- 平台后台已经在做“从对话/笔记抽取事实写进 MEMORY”，我们的蒸馏是**补充的策展提案**：用于把每日笔记里还没进长期记忆、或被平台漏掉的持久事实提交给主人确认；不重复平台调用，也不假装替代平台。
- 候选多不等于都要写。优先选：长期偏好/规则/已确认决定/纠错教训/稳定事实；一次性的进度、临时数据、情绪化表达不选。默认 `--since-days 3` 是常用的增量窗口。

### 4. 回写：宁可中止，不可静默破坏

`apply` 只把选中的候选并入 `MEMORY.md` 末尾的受管区块（`<!-- fleet:memory-curation v1 begin/end -->`）：

1. 读取基线并算指纹；本地备份旧全文与旧受管块到 `state/memory/backups/<account>/<UTC>/`；
2. 预算校验（超硬阈值拒绝，`--allow-over-budget` 才放行）；
3. 写前紧邻重读：变了 → `conflict` 中止（平台后台并发重写是常态）；
4. 分块写入 → 回读验证全文/区块/每条候选/长度；失败尝试恢复旧文；
5. 成功后才更新 `state/memory/<account>/ledger.json`；重复 apply 是 `noop`。

同账号的 `apply` 全程持有 `state/memory/<account>/.apply.lock` 本地文件锁，备份目录用原子 `mkdir` 抢占唯一名字，避免两个本地进程同时写互相覆盖。远端缺失用结构化的 `RemoteNotFound`（仅 HTTP 404/410 或 `error.code=not_found`）判定，任何 500/正文含 "not found" 的临时错误都会 fail-closed 中止，不会把 MEMORY 当成空文件覆盖。回读不一致时先重读：若平台已追加新内容则报 `conflict` 保留现场，不盲目回滚；只有确认远端仍是本次写入的损坏版本才恢复旧文，并再次回读确认恢复结果。

**压缩/去重**用 `--replacement <新全文>`：适合人工或 Agent 先把 MEMORY 重写得更短、把长细节移到 `Detail Files` 指向的详情文件，再整篇替换。默认拒绝删除/改写非受管原有人工行；需要删时必须显式 `--allow-remove`，且所有被删/改的行先归档 `removed-lines-<ts>.md`。

### 5. 验收与节奏

- 每次 apply 选 `--dry-run` 先看统计；真实 apply 后重新 `audit --live` 看 health/预算变化。
- 写后等新会话问助手是否按整理后的口径回答；不要只凭 HTTP 200 宣布记住。
- 建议节奏：每周 `snapshot + audit --live`；每次平台每日笔记积累 2–3 天后 `distill --since-days 3` 做增量评审；每月做一次 `replacement` 深度压缩（把已完结项目移出 MEMORY 到 topics/工作区文件）。`L1-memory/INSTALL.md` 的 V0–V6 仍是调教生效的最终验收。

## 防坑

- **加密/凭据永不进 MEMORY**：整理时若发现密钥、cookie、密码、证件号，不是“移走”，而是从记忆里删除并只留存放位置。
- **推测不写成事实**：保留来源/日期/证据强度；`audit` 不能判断语义真假，`distill` 只提候选。
- **平台并发**：后台合并 MEMORY 期间 apply 可能 conflict，这是护栏生效不是 bug；等合并结束重新快照。
- **HTML 标记存活**：受管块依赖注释标记。平台每小时后台重写是否长期保留尚未验证；若被吃掉，用 `--replacement` 人工维护并记录。`L1-memory/INSTALL.md` §6 还有旧的存活实验步骤可供参考。
- **不要把快照/备份提交**：`state/` 已 gitignore；快照含私人画像与记忆原文，只能留在本机。
