# 调教 `fleet.tune`

`L1-memory/` 是调教层的**规范与模板**（SOUL / MEMORY / USER / AGENTS / PROACTIVE 标记块、V0–V6 验收）。`fleet.tune` 则提供可执行的工程护栏：验证标记块、审计站立文件（每轮注入的上下文）是否膨胀/重复/过期，以及**沉淀记忆整理 / 防腐烂**流水线。

## 命令

```bash
# 只读校验 L1 标记块（默认检查 L1-memory/blocks）
python -m fleet tune blocks
python -m fleet tune blocks --json

# 沉淀记忆整理：snapshot（只读拉取）→ audit → distill → apply（写回）
python -m fleet tune memory snapshot --account main
python -m fleet tune memory audit   --snapshot <快照目录> [--json] [--strict]
python -m fleet tune memory audit   --live
python -m fleet tune memory distill --live --since-days 3 --out state/proposal.json
python -m fleet tune memory apply   --proposal state/proposal.json --dry-run
python -m fleet tune memory apply   --proposal state/proposal.json

# 深度整理/压缩：用本地新全文替换，默认拒绝删除非受管原有行
python -m fleet tune memory apply --replacement state/MEMORY.new.md --dry-run
python -m fleet tune memory apply --replacement state/MEMORY.new.md --allow-remove
```

`audit/distill` 默认从本地快照/目录读取（`--snapshot DIR` 或 `--dir DIR`，后者是家目录同构的离线目录）；加 `--live` 会先用协议只读拉一份新快照再分析。`snapshot --out DIR` 可指定输出目录。

## 1. `blocks`：L1 标记块体检

扫描 `L1-memory/blocks/`（`--dir` 可覆盖），检查每个文件的 `<!-- multi-agent-fleet:l1 v1 begin -->` / `end` 是否成对、唯一、版本一致、顺序正确、是否空块，报告文件大小与危险授权词（如“预授权/视为放行/长期有效”等，带简单否定豁免，例如“禁止跳过审批”不算）。只报告不修改；结构异常退出码 1、目录不存在 2。

## 2. `memory snapshot`：只读快照

通过 `fleet.work.WorkClient`（只调用 `stat/list_dir/read_bytes`，不写远端）把以下内容拉到 `state/memory/snapshots/<UTC时间戳>/`：

- `standing/`：`MEMORY.md`、`AGENTS.md`、`USER.md`、`SOUL.md`、`IDENTITY.md`、`PROACTIVE_PREFERENCES.md`、`TOOLS.md`、`HEARTBEAT.md`（存在才读；不存在记 `missing`）；
- `notes/`：`memory/` 下所有 `*.md`（每日笔记、people/groups/topics 索引等，递归有深度/数量上限）；
- `manifest.json`：每个文件的相对路径、本地相对路径、大小、修改时间、来源；含 `account/created_at/source/missing/errors/skipped`。

快照只写 `state/`（已 gitignore），含个人画像与记忆原文，**不得提交或外传**。

## 3. `memory audit`：记忆体检（上下文腐烂预警）

纯确定性分析，不调用 LLM。输入为快照或任意与 VM 家目录同构的目录（`MEMORY.md`、`memory/YYYY-MM-DD.md` ...）。

| 维度 | 默认阈值/规则 | 输出 code 示例 |
|---|---|---|
| 单文件预算 | MEMORY.md 8000 warn / 16000 hard；AGENTS.md 6000/12000；SOUL/USER 3000/6000；IDENTITY 1500/3000；PROACTIVE_PREFERENCES 1200/2500；其他 4000/8000（字节） | `BUDGET_FILE_WARN/HARD` |
| 站立文件合计 | 20000 warn / 32000 hard | `BUDGET_TOTAL_WARN/HARD` |
| 完全重复行 | 去 markdown 标记/空白/大小写归一化后 ≥24 字符，同文件/跨文件重复 | `DUPLICATE_LINE` |
| 近重复行 | 规范化后的近重复（bigram 相似度），提示核对合并 | `NEAR_DUPLICATE_LINE` |
| 失效工具引用 | 内置已核实的废弃名 `media.generate_image` → 现行 `media.image_gen`；行内有“作废/旧版/取代/不要/禁止/已删除/deprecated”等警告/否定语境则不报 | `STALE_REFERENCE` |
| 超长行 | >500 字符，建议拆条或下沉 `Detail Files` | `LONG_LINE` |
| 每日笔记 | 统计数量/大小/日期范围/条目数/claim 数；超过 14 天的笔记提示归档候选；`MEMORY.md` 缺 `Detail Files` 索引给 info 提示 | `NOTE_OLD` 等 |

预算阈值可用 `--memory-warn/--memory-hard/--standing-warn/--standing-hard/--note-max-age-days` 覆盖。输出 `files/totals/notes/duplicates/issues/largest_files/recommendations/score/health/summary`；`health` 为 `ok|warn|hard`（或报告中的 hard 状态）。默认退出码 0，`--strict` 时存在 warn/hard 返回非零。

## 4. `memory distill`：每日笔记 → 长期记忆候选

只读、确定性的「蒸馏提案」：

- 解析 `memory/**/YYYY-MM-DD.md` 中 `- [tag|level] 文本`（平台后台写入的 `[fact|medium]` 等）主条目并保留续行/claim id/来源/日期；普通 bullet 只有命中持久信号词（决定/定稿/确认/以后/取消/改为/不要/必须/实测/当前/结论/规则/偏好…）才候选；跳过 About/说明行与纯流水账。
- 与现有 `MEMORY.md` 行做规范化相似度/包含去重（阈值约 0.72）；与历史 ledger 已应用条目去重；同批内去重（保留较新）。
- 长候选（>400 字符）标 `suggest_detail=true`，建议下沉详情文件而不是塞进每轮注入的 MEMORY。
- `--since-days N` 只看最近 N 天笔记。产出 `proposal-<UTC>.json`（默认 `state/memory/<account>/proposals/`）及同名 `.md` 摘要；`--json` 把 proposal 打到 stdout。候选含 `id/text/source/date/tags/claim/score/suggest_detail`。

> 蒸馏不是自动写入。长期记忆里“什么才算持久事实”有判断成分，提案要由主人/经理审阅后 `apply`（可 `--pick ID`/`--exclude ID` 选择）。

## 5. `memory apply`：安全沉淀回写

默认只做一件事：把 proposal 候选并入远端 `MEMORY.md` 末尾的**受管区块**，块外原文一字不动：

```markdown
<!-- fleet:memory-curation v1 begin -->
## 沉淀补编（fleet memory-curator）
- [YYYY-MM-DD] 候选文本（来源 memory/...）
<!-- fleet:memory-curation v1 end -->
```

护栏（缺一不可）：

1. **备份**：读基线后立即把旧 `MEMORY.md` 全文保存到 `state/memory/backups/<account>/<UTC时间戳>/MEMORY-<ts>.md`，旧受管块另存 `managed-block-<ts>.md`；同秒重名自动加后缀。
2. **乐观并发**：写入前紧邻再读一次，若内容相对基线变了（平台后台合并大约每小时会重写 MEMORY，实测数秒内也可能增长）→ 抛 `conflict` 中止，不写远端/ledger/备份。
3. **幂等/保留**：已有受管块则保留旧受管条目、只追加新候选；按 ledger（claim/hash/candidate_id）与已有文本去重，重复 apply 为 `noop`，不写、不建备份、不改 ledger。
4. **预算**：合并后若超过 MEMORY.md hard 阈值默认拒绝（`--allow-over-budget` 显式绕过；warn 只提示）。
5. **回读校验**：写入后用 `read_text` 回读，验证全文包含新区块、每个候选、长度正确；失败尝试写回旧文并报 `verification_failed`。
6. **ledger**：只有成功后原子写 `state/memory/<account>/ledger.json`（entries: claim/hash/candidate_id/applied_at/source）。
7. **`--replacement FILE`**：用于人工/Agent 深度压缩重写全文。校验非空/编码/预算；默认**拒绝删除或改写非受管原有人工行**，必须显式 `--allow-remove`；所有被删/被改的行先归档到 `removed-lines-<ts>.md`；同样并发检测、回读校验、写失败恢复。
8. **`--dry-run`**：不写远端、ledger、备份，只报告将新增/删除多少行、是否超预算/冲突。

失败异常统一为 `ApplyError(code, message)`，code 含 `over_budget/conflict/verification_failed/write_failed/removal_blocked/malformed_managed_block/empty_replacement/invalid_encoding/invalid_selection/invalid_proposal`。

## 边界与诚实声明

- **平台后台蒸馏仍然存在且是主路径**：Muse 自己会把每日笔记合并进 MEMORY.md（并在 `~/dreams/alignment/` 生成反思）。`POST /memory/consolidate` 实测只返回 `accepted:false`（平台调度，不能手动触发）。本工具**不替代**它，也绝不声称能触发它。
- 远端协议没有 CAS：并发检测只覆盖“写入前重读”之前的变更；重读与写入之间的极短竞争、以及写入后平台后台再次覆盖，客户端无法完全阻止——写后回读能发现本次写入损坏并尝试恢复。**不要在平台正在后台合并的窗口期强行覆盖 MEMORY**；出现 conflict 就等后台合并结束再快照/重试。
- `apply` 只追加/替换自己受管的区块或经明确授权的人工替换，不自动理解语义、不做“记忆删改自动决策”。真实语义是否正确仍由主人判断；整理后按 [L1-memory/INSTALL.md](../../L1-memory/INSTALL.md) 的验收口径做新会话核对。
- 受管块依赖 HTML 注释标记；平台后台重写是否保留标记尚无长期受控实验（旧 INSTALL 也标注标记块存活未验证）。`audit` 可观察到标记是否仍在；若被平台吃掉，改用人工 `--replacement` 流程并重新评估。
- `fleet.tune` 不调用 LLM、不联网（除 `--live`/`apply` 走协议）、不改 `L1-memory/` 里的模板；模板安装与 V0–V6 验收仍是主人主导。

## 代码位置

`fleet/tune/memory_policy.py`（阈值与预算）、`memory_audit.py`、`memory_distill.py`、`memory_apply.py`、`snapshot.py`、`blocks.py`、`commands.py`。测试：`tests/test_tune_*.py`（67 项离线，假 WorkClient + tmp_path，含同事件循环并发/取消/回滚/注入/部分失败回归）。更完整的工作原理与运维节奏见 [memory-curation.md](memory-curation.md)。
