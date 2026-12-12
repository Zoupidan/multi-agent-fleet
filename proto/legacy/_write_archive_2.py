# -*- coding: utf-8 -*-
"""Write archive part 2 (sources 15-27 + _NOTES.md)."""
import os, io

OUT = r"D:\Box\muse jiabrake\raw\muse\memory"
FETCHED = "2026-11-29"
FILES = {}

FILES["15-leaked-docs-forget-skill.md"] = f"""---
source_url: https://github.com/asgeirtj/system_prompts_leaks （Meta/muse-agent/skills/forget/SKILL.md）
publisher: 泄露运行手册镜像
published_at: 同上
evidence_grade: B
fetched_at: {FETCHED}
local_copy: raw_html/muse-agent/skills__forget__SKILL.md, skills__forget__references__artifact-inventory.md
---

# forget 技能：遗忘的真实流程

## 工具与流程
1. `forget.plan {{}}` —— **只读规划器**，产出"受影响物料清单"（artifact inventory），不改任何东西。
2. （按需）向用户提**一个**确认问题。
3. `forget.confirm {{}}` —— 执行。

## 执行范围（比"删一条记忆"大得多）
- 对话历史、笔记、偏好、目标、已排期任务、已创建物料、搜索结果，以及"任何可能把它写回去的在途工作"。
- 直接编辑 `~/memory/shopping/PROFILE.md`、`~/memory/travel/PROFILE.md`。
- 只允许 `rm -- <精确路径>`，**禁止** `rm -r` 与通配符。
- 写入 `~/workspace/memory/forget/pending.json`，结构 `{{"claims":[...],"citations":[...]}}`，里面放 **claim ID + 定位符**（`MEMORY.md#L<行号>`、`memory/<date>.md#L<行号>`），**不放原文**。
- 之后撤回主张与派生材料，再刷新记忆检索；**只有在新一轮验证通过后**才可以说"已遗忘"。

## 三条硬结论
1. **"删除 ≠ 遗忘"是设计而非 bug**：技能自己就承认原始消息仍对用户可见，并且**不主动告知**用户这一点（内部一致性可疑，值得单独观察）。
2. 记忆条目与**主张（claim）**是两级结构：删的是 claim + 派生，不是文件里的字。
3. 遗忘要"防回流"：连排队中/运行中的画像任务都要检查，否则会被写回。
"""

FILES["16-leaked-docs-db-schema.md"] = f"""---
source_url: https://github.com/asgeirtj/system_prompts_leaks （Meta/muse-agent/skills/muse_db/references/schema.md 及各表页）
publisher: 泄露运行手册镜像
published_at: 同上
evidence_grade: B
fetched_at: {FETCHED}
local_copy: raw_html/muse-agent/skills__muse_db__references__schema.md
---

# 数据库 schema：记忆的检索与结构化层

## `memory.*` 表（cell 外的 PostgreSQL `muse.db`）
| 表 | 关键字段 | 作用 |
|---|---|---|
| `memory.entries` | `memory_entry_id`、`memory_uri`(unique)、`chunk_id`、`source_type`、`status`、`privacy_class`、`confidence`、`citation_path`、`line_start`、`line_end`、`title_text`、`body_text`、`reason_text` | 分块索引 + **行号级出处** |
| `memory.embeddings` | `embedding vector(384)`、FK → entries / `memory.embedding_models` | 向量检索（384 维） |
| `memory.claims` | `claim_id`、`run_id`、`kind`、`salience`、`claim_text`、`quote`、`speaker`、`evidence_handles jsonb`、`supersedes_claim_id`、`status` default `active`、`confidence`、`first_seen`、`reinforced_at`、`valid_until`、`source_path`、`source_line` | **主张级**记忆 + 覆盖链 |
| `memory.entry_attributes` | `attribute_name`、`scalar_value` | 结构化属性过滤 |
| `memory.metadata` | 更新时间等 | 子系统元数据 |
| `memory.embedding_models` | 名称、维度、距离度量 | 嵌入模型登记 |

## 其他与记忆相关的表
- `self_improvement.relationship_briefs` —— 人际关系简报
- `self_improvement.runs` / `objective_state` / `proactive_changes` —— 后台改进任务的运行与状态
- `agent.session_memory_capture_deadlines`（`root_session_id` PK、`session_id`、`reason`、`due_at_ms`）→ **会话结束后"补记记忆"的截止调度**
- `agent.context_items`、`agent.compactions`、`runtime.summaries` → 上下文压缩与摘要

## 判读
1. 检索是**全文（tsvector）+ 向量（pgvector 384）混合**，结果带 `path#L<行号>` 定位。
2. `claims.supersedes_claim_id` + `status` + `valid_until` 构成"时间化记忆"：旧主张不被删除，而是被标记失效 → 与 `MEMORY.md` 的 supersede 语义对上。
3. **"文件为准还是库为准"未确定**：schema 存在 ≠ 双写一致；Qiita 明确把"写入顺序、能否从索引重建、最终正本"列为未解（见 `20`）。
"""

FILES["17-leaked-docs-memory-import-prompt.md"] = f"""---
source_url: https://github.com/asgeirtj/system_prompts_leaks （Meta/muse-agent/assets/onboarding_tour/memory_import.md）
publisher: 泄露运行手册镜像
published_at: 同上
evidence_grade: B
fetched_at: {FETCHED}
local_copy: raw_html/muse-agent/assets__onboarding_tour__memory_import.md
---

# 记忆迁移：可移植记忆提示词（portable memory prompt）

## 机制
1. Settings → Data controls → **Import memory**（iOS / Android / Web）。
2. 两条路径：
   - **Copy prompt** → 粘到别的助手 → 把它生成的结果粘回来；
   - **上传 ZIP ≤ 100 MB**（支持 ChatGPT / Claude / Gemini / Meta AI 导出）→ 选 **"Summarize into memory"**。
3. 明确限制：**只上传 ZIP 不会自动保存记忆**；不迁移设置；不还原原始对话。

## `<portable_memory_prompt>` 原文规格（逐字要点）
- 用**第三人称**条目（bullet）；
- 不确定的内容标 **"(inferred)"**；
- 全文上限 **2000 词**；
- 固定小节：Identity / Profession & work / Communication preferences / Recurring people / Health & dietary / Interests & hobbies / Ongoing projects / Working style & values / Tools & environment / Anything else durable。

## 意义
- 这是"跨产品记忆可移植"的产品化形态，也是唯一能看到 Meta 自己如何**定义记忆边界**（什么算 durable）的官方措辞来源。
- 2000 词上限 + 十节结构 → 迁移后的记忆是"压缩画像"，不是全量历史。
"""

FILES["18-leaked-docs-client-surfaces-and-chat-search.md"] = f"""---
source_url: https://github.com/asgeirtj/system_prompts_leaks （Meta/muse-agent/docs/client-surfaces.md）
publisher: 泄露运行手册镜像
published_at: 同上
evidence_grade: B
fetched_at: {FETCHED}
local_copy: raw_html/muse-agent/docs__client-surfaces.md
---

# 客户端表面：主对话、副聊天与两种"搜索"的区别

## 副聊天（side chat）
- 按话题组织一段对话；**上下文分开，但记忆是同一份**（一个用户只有一个 agent）。
- 所有会话都是"用户 ↔ Muse"，没有群聊。

## 两种检索，别混
| | 聊天搜索（客户端） | `memory_search`（agent 工具） |
|---|---|---|
| 索引 | 服务端全文索引，覆盖**主对话 + 所有副聊天（含已归档）**、每条可见消息 | `MEMORY.md` + `~/memory/` 的语义/混合检索 |
| 匹配 | 整词、大小写不敏感、最新优先；排除隐藏的系统/后台消息 | 相关性排序，带 `path#L行号` |
| 删除语义 | 删除即从索引移除 | 记忆条目独立 |

## 关键细节
- 在**主对话与"个人副聊天"**中，`memory_search` 会**额外**返回一段 "Past conversations"（关键词命中）；该段落**可能失败**。
- 这解释了"为什么 agent 有时能背出很早的原话"：不是记忆记住了原文，而是聊天全文索引可以被检索。
- 与 `docs/memory.md`（见 `14`/`12`）呼应："never every message" —— 检索命中不等于全量转录。

## 对"记忆层次"的贡献
把"记忆"和"聊天历史检索"分成两条管道，是本档案分层表里必须单列的一层。
"""

FILES["19-dailydev-6-8gb-digest.md"] = f"""---
source_url: https://daily.dev/posts/i-asked-meta-s-muse-for-its-filesystem-and-it-sent-me-6-8-gb-vdevyqj0t
publisher: daily.dev（转载 / 摘要 Lobsters 讨论，原文来自 mouse.dev）
published_at: 2026-09-23/24
evidence_grade: C（二次摘要）
fetched_at: {FETCHED}
---

# daily.dev 摘要：6.8 GB 导出里的记忆系统

## 摘要给出的机制（与泄露文档一致）
- 记忆以 `~/memory/` 与 `~/MEMORY.md` 的明文 Markdown 存储；
- **每小时**后台任务把新主张与源消息比对，记录引用、消息 ID、claim ID；
- Postgres 提供可检索层：`memory.entries`（分块 + 行引用）、`memory.embeddings`（384 维）、`memory.claims`（证据与状态）；
- 工具 `memory_search` / `memory_explain` 用于检索与溯源；
- **每晚 "dream" 自我反省任务**；
- 约 68 个 skill 集成；捆绑了未使用的 Codex CLI；被举报到 Meta 赏金计划后判为 "Not Applicable"。

## 定级
二次摘要，仅作**交叉印证**用；具体字段一律回引 `16`（schema 原文）与 `10`（Verge 原报道）。
"""

FILES["20-qiita-reverse-engineering-summary.md"] = f"""---
source_url: https://qiita.com/hisashi-ito/items/c1e520d8311c4f6ac284
publisher: Qiita（@hisashi-ito）
published_at: 2026-11（汇总 2026-09 以来的公开取证）
evidence_grade: B（系统性综述，逐条标注"观测/再構成/仮説"）
fetched_at: {FETCHED}
local_copy: raw_html/s10-qiita-muse-reverse-summary.txt（125 KB）
---

# 最完整的一篇第三方综述：记忆的数据流与未解项

## 表 6：数据种类 → 置放位置 → 写者 → 读者
| 数据 | 位置 | 谁写 | 谁读 |
|---|---|---|---|
| 常设文件（AGENTS/SOUL/IDENTITY/USER/MEMORY/TOOLS/HEARTBEAT/PROACTIVE_PREFERENCES） | VM 内 Markdown | agent、用户 | **每轮注入提示词** |
| 日期笔记、人物/群组页、`bank/`（world/experience/opinions） | `~/memory/` Markdown | agent、**每小时任务** | `memory_search` / `memory_get` / `memory_explain` |
| 记忆索引 | PostgreSQL（全文 + 384 维向量） | 索引任务 | `memory_search` |
| `FEEDBACK.md`（偏好） | `~/FEEDBACK.md` | agent | 6 小时一次的跟进筛选 |
| 夜间反思 | `~/dreams/` | Dreaming | agent |
| 垃圾箱 | trash 命名空间 | — | **30 天后自动清理** |

## 周期任务（图 11）
6 小时跟进筛选 / **每小时记忆抽取与人物记录** / 每日 Studying / **每晚 Dreaming** / 每天 24 格 feed（feed pulse 00–23）。
处理阶段名（`window_summary`、`extract`、`verify_claims`、`apply_claims`、`reconcile_memory`、`select_notification_suggestions`、`publish`、`gate`）→ 明确是 LLM 管线。

## 对本档案最重要的三个"未解"
1. **检索是否每轮自动前置（pre-inference recall）？** Kuehn 只见工具调用；Adwankar 从二进制符号读到"推理前召回阶段"，但无运行时观测 → **未证实**。
2. **文件与数据库谁是正本？** 写入顺序、能否从索引重建、一致性策略 → **未证实**。
3. **各周期任务是否每次都调模型、是否对所有账号启用** → **未证实**。

## 其他可引用结论
- 记忆里**不写**凭据、代码、卡号、证件号，只记"存在与位置"；但 Futuresociety 指出每小时抽取的指令**没有**健康/性/宗教/政治的敏感类别规则，且购物画像样例里存了门禁码、卡号后四位、过敏史（属**规则缺口**指控）。
- "忘记"只改记忆笔记，**对话记录仍在**，且仍会被 agent、上下文摘要、后台记忆任务读到。
- 记忆嵌入与 fleet-learning outbox **被指**发布到 VM 之外的中央侧；Meta 未就此说明（官方"VM 为准"的说法与派生数据外流是**两个议题**）。
- 与 LangMem 的对应（作者自称**假说**）：`USER.md`/`MEMORY.md` = semantic，日期笔记 = episodic，`AGENTS.md`/`TOOLS.md` = procedural，每小时记忆整理 = background。
"""

FILES["21-codepick-architecture-zh.md"] = f"""---
source_url: https://codepick.dev/zh/guides/muse-architecture/
publisher: codepick.dev
published_at: 2026-10/11
evidence_grade: C（中文架构解读，非一手取证）
fetched_at: {FETCHED}
---

# 中文架构解读：Agent Loop / 专属 VM / 记忆与后台任务

## 可用的判读
1. Meta 产品说明确认**用户可查看与编辑 Memory 文件**。
2. 回传文档呈现了"几种不同的信息处理方式"：常设文件（每轮注入）／按需检索的记忆／后台任务产物——与 `20` 的表 6 同构。
3. **易误读点（值得记下）**：`memory_search` 搜的是**记忆**，`chat.read_messages` 读的是**指定聊天**，客户端另有**聊天搜索**；不能因为某个 agent 工具的范围，就推断"产品没有聊天搜索"。

## 定级
二手解读，不用于定级任何机制；仅用于中文表述与常见误解的澄清。
"""

FILES["22-attrip-dreams-journal.md"] = f"""---
source_url: https://attrip.jp/229745/
publisher: attrip.jp（个人博客，引用 Reddit r/MuseAgent 帖与日本用户实测）
published_at: 2026-10-30（更新 2026-11-03）
evidence_grade: C
fetched_at: {FETCHED}
---

# "Muse 的日记在哪"：`dreams/` 的用户侧可读性

## 观察（C 级，但可复现）
1. 用户记录：日记式文本在 **System Files → `dreams/`** 目录，**每晚**写入。
2. 手机端路径：聊天页右下"◇○△□"图标 → 右上"…" → **System Files** → `dreams` → 按日期打开。Web 端在 Library → System Files。
3. 另一用户（もにゃ）整理的可见结构：
   - `MEMORY.md` = 含偏好与来龙去脉的**长期记忆摘要**；
   - `memory/` = **按日**记忆 + **按人**记录；
   - `~/dreams/alignment/derived/ALIGNMENT_SYNTHESIS.md` = "Muse 如何理解你"的综合篇。
4. 作者提醒：这些是用户侧调查，**不构成全环境通用规格**；且截图无法核对文件日期/文件名/正文一致性。

## 提供的可复用提示词（用于读取已存日记，不新写）
> 读取 System Files 的 dreams 里关于我的日记式记录，打开最新文件，显示日期、文件名与已存正文原文；找不到或读不了就直说；**不要新建日记**。

## 价值
这是"记忆文件用户可读"从"可编辑 Memory.md"扩展到 **dreams 目录用户可遍历**的现场证据，与 `12`（`~/dreams/alignment/derived/ALIGNMENT_SYNTHESIS.md` 在系统提示中被引用）互相印证。
"""

FILES["23-wired-muse-profiles.md"] = f"""---
source_url: https://www.wired.com/story/muse-creates-detailed-profiles-of-all-your-friends-and-family/
publisher: WIRED
published_at: 2026-10（报道研究者 Karan Joshi 的提取结果）
evidence_grade: B
fetched_at: {FETCHED}
local_copy: raw_html/s14-wired-muse-profiles.txt
---

# WIRED：Muse 为你的亲友逐一建档

## 原文关键句
> "Muse can use its 'memory' (aka **structured text files**) to collect information about your relationships and the important people in your life. It can then make suggestions…"

> 专家评述（CDT AI Governance Lab 主任 Miranda Bogen）：Muse 对**关系与联系人**的侧重明显强于一般助手。

## 提取到的指令特征
- 为"用户生活中的每一个人"建页，**每小时**运行；
- 覆盖家人、伴侣、朋友、同事、"协作伙伴"、用户关注的人；
- 小节：Facts / History / The relationship / In common / Open threads / Strengthening；
- "**invented details are worse than an empty page**"（编造比留空更糟）。

## 定级
媒体独立取证 + 与泄露 `docs/self_improvement.md`（`13`）的 Relationships hourly 一致 → B。**小节名逐字**仅此一源，引用时标注。
"""

FILES["24-time-muse-dossier.md"] = f"""---
source_url: https://time.com/article/2026/10/06/meta-muse-ai-agent-privacy/
publisher: TIME
published_at: 2026-10-06
evidence_grade: B
fetched_at: {FETCHED}
local_copy: raw_html/s15-time-muse-dossier.txt
---

# TIME：Muse 在给你建一份持续更新的档案

## 原文关键句
> "Muse… is building **continuously updated dossiers** on its 4 million users, focusing on who matters to you, what you desire, and what kind of nudges shape your behavior…"

> "**Each hour**, Muse updates its dossiers on you and the people you've mentioned in chats, messages, and emails that Muse has read. **These pages amount to a map of each user's social relationships.** They record details of how you and your contacts met, your shared interests, your disputes, and 'tensions and alliances'…"

> "Muse is designed to infer users' goals, including those you '**have not said out loud**.'"

> Meta 回应（发言人）："Each person stays in control of their Muse… and can always tell it to 'forget' specific things it's learned."

## 判读
- "每小时更新"、"张力与联盟"、"推断未说出口的目标"——与 `13`（hourly Relationships、Studying 提出未明说目标）、`23`（WIRED）三源互证。
- 用户规模 400 万为 TIME 口径，随时间为历史值。
"""

FILES["25-verge-friends-consent.md"] = f"""---
source_url: https://www.theverge.com/tech/1011938/muse-ai-data-friends-consent
publisher: The Verge
published_at: 2026-10-15
evidence_grade: B
fetched_at: {FETCHED}
local_copy: raw_html/s16-verge-friends-consent.txt
---

# The Verge：被建档的人没有同意

## 原文关键句
> "After security researchers extracted Muse's operating instructions, they discovered an internal process that **compiles and updates profiles of every single person in a user's life on an hourly basis**. The goal… is to build an intimate and detailed portrait of a person's life."

> Meredith Whittaker："Meta says Muse only remembers what you choose to share. But the idea that people are making an informed choice in this case is laughable…"
> Eva Galperin（同文）：批评 Muse 收集他人数据的默认姿态。

## 与记忆架构的关系
- 这条线是"记忆系统的**第三方数据**分支"：`~/memory/people/`、`~/memory/groups/` 收录的是**非用户**的信息。
- 伦理争点不在"存哪里"，而在"**被写的人不知情**"；Meta 的回应始终是"用户可控 + 可以 forget"，但 forget 只能由用户发起。
"""

FILES["26-zhihu-teardown-blocked.md"] = f"""---
source_url: https://zhuanlan.zhihu.com/p/2094321463033710247 ; https://zhuanlan.zhihu.com/p/2097027065925072317
publisher: 知乎专栏（中文深度拆解，两篇：Grok Bot 篇 / Muse 篇）
published_at: 2026-10-14（据检索摘要时间）
evidence_grade: C（原文 403，仅有搜索引擎摘要）
fetched_at: 抓取失败 2026-11-29
status: BLOCKED（HTTP 403 Forbidden，直连与抓取代理均被拒）
---

# 【抓取失败记录】知乎 Muse 拆解

## 失败详情
| 目标 | 结果 |
|---|---|
| `zhuanlan.zhihu.com/p/2094321463033710247` | `HTTPError: HTTP Error 403: Forbidden` |
| `zhuanlan.zhihu.com/p/2097027065925072317` | 同上 |
| 计划中的镜像（36kr / jnexpert / pedaily） | 未定位到对应转载页，未取得 |

## 从检索摘要可确认的论点（转述，未经原文核对）
1. **一个用户只有一个 agent**：没有 Bot 名册、没有群聊；主对话从第一天延续，话题多了开副聊天，**上下文分开、记忆同一份**。
2. 云电脑里的文件结构与 OpenClaw 高度一致：`SOUL.md`、`IDENTITY.md`、`USER.md`、`MEMORY.md`、`AGENTS.md`、`HEARTBEAT.md` "一个不差"。
3. 转述 X 上最流行的说法"**Muse 就是给普通人用的 OpenClaw**"；Meta 回应"代码从零写"，但承认产品上"深受启发"。
4. 首发仅美国/加拿大。

## 处理原则
- 第 1、2、4 点已有独立来源（`18` 副聊天与单 agent、`14` 文件清单、`08` 首发地区）→ 不依赖此篇。
- 第 3 点（OpenClaw 血缘）维持 **未证实**：Meta 否认代码复用，仅承认产品启发。

## 补录建议
用可访问知乎的环境保存两份 HTML 到 `raw_html/`，或将正文摘录为纯文本；取到后把本卡升为正常来源卡。
"""

FILES["27-reddit-and-community-reports.md"] = f"""---
source_url: https://www.reddit.com/r/MuseAgent/ （帖："Your Muse Agent Keeps a Journal About You"）；App Store 评论区
publisher: 用户社区
published_at: 2026-10 前后
evidence_grade: C
fetched_at: 2026-11-29（经 `22` 与检索摘要转引，未逐帖抓取）
---

# 用户侧零散报告（C 级，仅作现象线索）

## 记录到的现象
1. Reddit r/MuseAgent：用户称 `System Files/dreams` 里有"关于我的日记"，**每晚**写入；有评论给出手机端打开路径与"让 Muse 把最新 dream 贴进聊天"的方法。
2. 有用户公开了自己的 dream 文本：内容包含"从一次计算被纠正的对话里，推断用户更需要亲近还是更需要实用"。
3. App Store 评论中出现对"记忆太多/太准"的不适感（单一来源，未核实）。

## 使用限制
- 全部为**轶事级**，不得用于支撑任何机制主张；仅用于标记"用户可感知的行为面"。
- 与 B 级来源冲突时，一律以 B/A 为准。
"""

NOTES = f"""# Muse（Hatch）记忆系统 — 档案总纲（_NOTES）

- 档案建立：{FETCHED}
- 目标：归档 Meta 个人 AI agent「Muse」的**记忆系统**公开可取证资料，回答"存什么 / 何时写 / 何时读 / 分几层 / 怎么检索 / 怎么忘 / 怎么迁移"。
- 共 **27** 份来源卡（`01`–`27`），全部含 `source_url / publisher / published_at / evidence_grade / fetched_at`。

## 一、证据分级与语言纪律
| 级别 | 含义 | 本档案中的代表 |
|---|---|---|
| **A** | Meta 一手（新闻稿 / 产品站 / Meta Research / 帮助中心原文） | `08`、`09`；`06`/`07` 为**未取到原文**的官方页 |
| **B** | 泄露的 `Meta/muse-agent` 运行手册；多家独立媒体取证；系统性逆向综述 | `12`–`18`、`10`、`20`、`23`、`24`、`25`、`01`–`05` |
| **C** | 单一来源、演示观察、二次摘要、社区轶事 | `11`、`19`、`21`、`22`、`26`、`27` |

引用纪律：B 级泄露文档一律以"文档这么写"表述，**不得**写成"Meta 官方声明"；C 级不得用于任何机制主张。

## 二、记忆分层（本档案的结论表）
| 层 | 载体 | 内容 | 写入时机 | 读取时机 | 证据 |
|---|---|---|---|---|---|
| L0 会话工作记忆 | `agent.context_items` / `agent.compactions` / `runtime.summaries` | 当前对话与压缩摘要 | 每轮 | 每轮入上下文 | B `16`/`20` |
| L1 常设注入层 | `MEMORY.md`、`USER.md`、`SOUL.md`、`IDENTITY.md`、`AGENTS.md`、`TOOLS.md`、`HEARTBEAT.md`、`PROACTIVE_PREFERENCES.md` | 提纯后的长期结论、用户画像、人格、约定 | **会话内"响应前"即写** + 后台每小时合并 | **每轮注入** | B `12`/`14`、A `08`（"可读可编辑"） |
| L2 情节层 | `~/memory/<date>.md` 日期笔记 | 逐日原始细节、完整轨迹 | 会话内 + 每小时 upkeep | 检索命中时 | B `13`/`14`/`20` |
| L3 蒸馏层 | `~/memory/bank/{{world,experience,opinions}}.md` | 世界事实 / 情节蒸馏 / 稳定价值判断 | runtime 托管（agent 只读） | 检索 / 注入 | B `12`/`14` |
| L4 关系层 | `~/memory/people/`、`~/memory/groups/`（各含 `INDEX.md`）、`self_improvement.relationship_briefs` | 每个重要他人/群组的档案 | **每小时** Relationships 任务 | `INDEX.md` **注入** + 命中后读文件 | B `13`、B `23`/`24`/`25` |
| L5 检索索引层 | PostgreSQL `memory.entries` / `embeddings(384)` / `claims` / `entry_attributes` | 分块 + 向量 + 主张与覆盖链 | 索引任务（后台） | `memory_search` / `memory_get` / `memory_explain` | B `16`/`20` |
| L6 反思层 | `~/dreams/`、`~/dreams/alignment/derived/ALIGNMENT_SYNTHESIS.md` | "什么奏效、什么破裂、你正在成为谁"、修补线程、行动综合 | **每晚** Dreaming | 被系统提示引用 / 用户可读 | B `13`、C `22`、B `10` |
| L7 聊天索引层（非记忆） | 服务端全文索引（主对话 + 全部副聊天，含归档） | 每条可见消息原文 | 实时 | 客户端搜索；主对话/个人副聊天中 `memory_search` 附带 "Past conversations" | B `18` |

> 关键区分：**L7 不是记忆**。很多"它怎么记得这么清楚"的观感来自聊天全文索引，而非记忆条目（`18` 明确 "never every message"）。

## 三、四个高置信度答案
1. **存什么**：明文 Markdown（`MEMORY.md` 三节 Facts/Preferences/Commitments + `~/memory/` 日期与人物页 + `bank/`），外加 Postgres 检索/主张索引。A 级只承诺"有可读可编辑的 Memory 文件"；文件级细节为 B。
2. **何时写**：**双通道**——(a) 会话内"学到就写、在回答之前"；(b) 后台 **每小时**（有新信号时）把新主张合并进 `MEMORY.md`，**新主张 supersede 旧主张**，旧痕迹留在日期笔记（`12`/`13`）。
3. **何时读**：**常设文件每轮注入** + **人物/群组 `INDEX.md` 索引注入** + **其余按需检索**（`memory_search`）。是否"每轮推理前自动前置召回"→ **未证实**（`20` 列为首要未解）。
4. **怎么忘**：`forget.plan` → 一次确认 → `forget.confirm`；清的是**主张 + 派生**（笔记、偏好、目标、排期、物料、在途画像任务），用 `pending.json` 存 claim ID 与行号定位符；**原始对话仍在**，且技能**不主动**告知用户（`15`）。官方口径"删记忆≠删所有记录"（A，`09` 的 data-handling 文档亦同）。

## 四、迁移与遗忘机制
- **迁移（导入）**：Import memory（`.zip` ≤ 100 MB，兼容 ChatGPT/Claude/Gemini/Meta AI 导出）+ `<portable_memory_prompt>`（第三人称、`(inferred)` 标记、**2000 词上限**、十节结构）；只上传 ZIP 不落记忆（B `17`，A 侧面印证 `03`）。
- **迁移（导出）**：Download your Muse data；Reset Muse 不可逆（A/B `03`/`09`/`07`）。
- **遗忘**：见上；另有 trash 命名空间 **30 天**自动清理（B `20`）。

## 五、已知缺陷与争点
1. **记忆里的敏感数据规则缺口**：不写凭据/代码/卡号/证件号（只记存在与位置），但每小时抽取指令**未见**健康/性/宗教/政治的敏感类别规则；购物画像样例存了门禁码、卡号后四位、过敏史（B `20` 转引 Futuresociety）。
2. **派生数据外流**：记忆嵌入与 fleet-learning outbox 被指发到 VM 之外的中央侧；Meta 仅就"用户能导出自己 VM 文件"说过"预期行为"，**未**就此说明 → **未证实**（B `20`）。
3. **第三方（非用户）建档**：每小时为他人建页，被写者不知情、无法 forget（B `23`/`24`/`25`）。
4. **"没有关闭记忆的开关"**：仅 WIRED 一家 → **未证实**（C/B 边界，`01`/`03`）。
5. **正本归属不明**：文件 vs Postgres 谁为准、写入顺序、能否从索引重建 → **未证实**（B `20`）。
6. **后台周期是否恒调 LLM / 是否全量开启** → **未证实**（B `20`）。

## 六、确认 vs 传闻（速查）
- **已证实（A/B 多源）**：可读可编辑 Memory 文件；跨对话记忆；会话内即时写 + 每小时合并；supersede 覆盖链；`memory_search`/`get`/`explain` 三件套；384 维向量 + 全文混合检索；`~/memory/people|groups` + `INDEX.md` 注入；每小时关系页；每晚 dreaming；forget 技能与"删除≠遗忘"；Import memory 与可移植提示词；Reset/Download。
- **未证实（C/单源）**：`memory/YYYY-MM-DD.md` 的确切文件名约定（泄露文档只说"dated notes under `~/memory/`"）；dream 的具体内部字段；"用户档案每小时刷新"作为产品承诺（机制有，承诺无）；OpenClaw 代码血缘（Meta 否认）；记忆无开关；Active Memory 在消费端的具体落地机制（官方只给概念定义）；Muse Wonder 的 Active Memory 是否已全量上线。

## 七、资料缺口（已记录，非静默遗漏）
| 缺口 | 原因 | 影响 |
|---|---|---|
| `06` Meta 帮助中心「自定义人格与记忆」 | `web_fetch` 404；`Invoke-WebRequest` 400；`curl` 000 | 官方 A 级原文缺席，入口路径依赖 B 级转述 |
| `07` Meta 帮助中心「管理你的 Muse 数据」 | 同上 | 同上 |
| `26` 知乎两篇深度拆解 | HTTP 403，未找到镜像 | 中文社群论点仅摘要级 |
| 36kr / jnexpert / pedaily 转载 | 未定位到对应页 | — |

**补录优先级**：`06`/`07`（任一可访问 meta.com 的环境即可）→ 36kr 镜像（用于核对 `26` 的 OpenClaw 血缘说法）。

## 八、文件清单
`01`–`05` agentwikis 概念页 ｜ `06`–`07` Meta 帮助中心（BLOCKED）｜ `08`–`09` Meta 一手 ｜ `10` The Verge 6.8GB ｜ `11` 上手演示 ｜ `12`–`18` 泄露运行手册（系统提示/自我改进/常设文件/forget/schema/import/客户端）｜ `19` daily.dev 摘要 ｜ `20` Qiita 综述 ｜ `21` codepick 解读 ｜ `22` attrip 日记 ｜ `23` WIRED ｜ `24` TIME ｜ `25` The Verge 同意 ｜ `26` 知乎（BLOCKED）｜ `27` 社区轶事

原始抓取物：`..\\..\\raw_html\\`（`.html` + `.txt`），泄露文档镜像在 `..\\..\\raw_html\\muse-agent\\`。
"""

FILES["_NOTES.md"] = NOTES

for name, body in FILES.items():
    p = os.path.join(OUT, name)
    with io.open(p, "w", encoding="utf-8", newline="\n") as f:
        f.write(body)
    print("WROTE", name, len(body))
print("total", len(FILES))
