# -*- coding: utf-8 -*-
"""Write archive part 1 (sources 01-14) into raw/muse/memory/."""
import os, io

OUT = r"D:\Box\muse jiabrake\raw\muse\memory"
FETCHED = "2026-11-29"

FILES = {}

FILES["01-agentwikis-memory-and-personality.md"] = f"""---
source_url: https://agentwikis.com/wiki/muse/wiki/concepts/memory-and-personality.md
publisher: agentwikis.com（第三方社区 Wiki，条目大量转述并链接 Meta 官方帮助中心原文）
published_at: 未标注（页面持续更新）
evidence_grade: B
fetched_at: {FETCHED}
collected_by: web_fetch（成功）
---

# Muse 记忆与人格：三个可编辑文件

## 核心结论
Muse 把"记忆/人格"暴露成**用户自己能打开、能改的纯文本文件**，官方入口在 App 的 Identity 面板。

## 要点
1. **三个可编辑文件**（这是全站被反复引用的基础事实）：
   - `Memory.md` / `MEMORY.md` —— 长期记忆：事实、偏好、承诺
   - `Soul.md` —— 人格、语气、边界（"你是谁"）
   - `Identity.md` —— 名字、角色、气质、emoji
2. 入口路径：Assistant 图标 → **Identity** → **Memory** → 编辑 `Memory.md`；Soul / Identity 同面板。
3. **"删除 ≠ 遗忘"**：删掉记忆条目不会同时清掉聊天记录、派生索引与后台任务留下的痕迹（该表述在 Meta 官方文档中亦有对应："Removing a memory does not by itself delete every record of that information."）。
4. 页面记录 WIRED 报道的说法：**Muse 没有一键关闭记忆的开关**（该主张仅见 WIRED，Meta 未确认 → 见 `05`、`23`）。
5. 与 OpenClaw 的相似性：文件命名体系（SOUL/IDENTITY/USER/MEMORY/AGENTS/HEARTBEAT）几乎一致；Nat Friedman 否认抄代码（"从零写"），承认产品上"深受启发"。Meta 未就代码血缘表态。
6. 记忆编辑不是全部：另有 System Files（Library 内）可看 `dreams/` 等目录（见 `22`）。

## 与本档案其他来源的关系
- 官方一手（帮助中心）未能直接抓取 → 见 `06`、`07` 的抓取失败记录。
- 文件级细节的**最强证据**是泄露的 `Meta/muse-agent` 文档树 → 见 `12`–`18`。
"""

FILES["02-agentwikis-index.md"] = f"""---
source_url: https://agentwikis.com/wiki/muse/wiki/index.md
publisher: agentwikis.com
published_at: 未标注
evidence_grade: B
fetched_at: {FETCHED}
---

# agentwikis Muse 知识库总览（用于确认条目覆盖面）

## 已收录概念页（本档案已逐页抓取）
- memory-and-personality（→ `01`）
- privacy-and-data-controls（→ `03`）
- sentinel-and-security-architecture（→ `04`）
- data-about-non-users（→ `05`）
- skills / models / connectors / web-browsing-and-the-vm（旁证：能力边界与模型谱系）

## 价值与局限
- 价值：把散落在 Meta 帮助中心、WIRED/TIME/The Verge 报道、以及逆向者博客里的说法**串成一条线**，并给出原文链接。
- 局限：二手汇总，个别处把"研究者观察"写成"产品规格"。凡涉及机制细节，本档案一律回落到一手来源（官方新闻稿 / 泄露文档 / 数据库 schema）后再定级。
"""

FILES["03-agentwikis-privacy-and-data-controls.md"] = f"""---
source_url: https://agentwikis.com/wiki/muse/wiki/concepts/privacy-and-data-controls.md
publisher: agentwikis.com
published_at: 未标注
evidence_grade: B
fetched_at: {FETCHED}
---

# 隐私与数据控制（记忆相关的开关、导出、导入、重置）

## 要点
1. **查看/编辑记忆**：Assistant 图标 → Identity → Memory → `Memory.md`；Soul → `Soul.md`；Identity → `Identity.md`；其余落 **Library → System Files**。
2. **Reset Muse**：不可逆，删除聊天历史、文件、进行中的任务。
3. **Download your Muse data**：Settings → Data Controls 导出。
4. **Import memory**：支持 `.zip`（上限 100 MB，兼容 ChatGPT / Claude / Gemini / Meta AI 导出）。
5. **训练开关默认打开**：Settings → Data controls → "Help improve our AI models"；官方口径是"不把对话或 VM 数据交给 Meta 广告系统"，但浏览行为仍会作为用户活动出现。
6. 记忆条目删除 ≠ 派生数据删除（同 `01` 第 3 点）。

## 交叉验证
- 训练开关、Reset、Download、Import 四项在 Meta 一手文档（`09` 泄露的 `docs/data-handling.md`、`12`–`18`）中均有对应，可信度高。
- "记忆无法整体关闭"仍是单一来源（WIRED）→ **未证实**。
"""

FILES["04-agentwikis-sentinel-and-security-architecture.md"] = f"""---
source_url: https://agentwikis.com/wiki/muse/wiki/concepts/sentinel-and-security-architecture.md
publisher: agentwikis.com
published_at: 未标注
evidence_grade: B
fetched_at: {FETCHED}
---

# Sentinel 与安全架构（决定"记忆能读到什么"的边界）

## 要点
1. 每个用户一台 **Muse Secure VM**（云上隔离 Linux），运行单元是 `systemd-nspawn` 容器（runtime cell），内含 Hatch 守护进程 + 工作区 + 工具。
2. cell **之外**：`hatch-safety`、privsep worker、`hatch-authd`（凭据代理）、**Sentinel**（唯一权限裁决者，L4/L7 出网检查、凭据代持、eBPF 标记污染流量）、独立 Postgres、推理/遥测代理。
3. cell 内外只用 Unix domain socket + `SO_PEERCRED` 通信。
4. 对记忆系统的含义：**记忆文件在 cell 内（明文 Markdown），检索索引在 cell 外的 Postgres**；凭据永远不进 cell 内的 Markdown（记忆里只记"存在与位置"，不记值）。

## 为什么放进记忆档案
"记忆存哪里、谁能读、能不能被外泄"是记忆架构的核心问题。此页给出容器级边界，配合 `08`（官方安全博客）、`16`（memory.* 表在 cell 外库）使用。
"""

FILES["05-agentwikis-data-about-non-users.md"] = f"""---
source_url: https://agentwikis.com/wiki/muse/wiki/concepts/data-about-non-users.md
publisher: agentwikis.com
published_at: 未标注
evidence_grade: B（转述 WIRED / TIME / The Verge 报道）
fetched_at: {FETCHED}
---

# 关于"非用户"的数据：每小时给每个人的档案

## 要点
1. **WIRED（研究者 Karan Joshi 提取的指令）**：Muse 被要求为"用户生活中的每一个人"建一页档案，**每小时刷新**；固定小节为 Facts / History / The relationship / In common / Open threads / Strengthening；明确要求"**编造的细节比空页更糟**"。
2. **TIME（2026-10-06）**：每小时更新用户本人及被提及者的 dossier，包含"分歧与张力"。
3. **The Verge（2026-10-15）**：批评者 Meredith Whittaker、Eva Galperin 称"没有实质性的退出方式"；Meta 发言人 Daniel Roberts 回应称用户始终可控、可以说 forget。

## 与泄露文档的对应
- 泄露的 `docs/self_improvement.md` 写明 Relationships 任务 **hourly**，页面落在 `~/memory/people/`、`~/memory/groups/`，并"按亲密度排序" → 报道与文档**互相印证**。
- 页面小节名（Facts / History / …）在泄露文档里未逐字出现 → 小节名按 **B/C 之间**处理：机制=可信，字段名=单一来源。
"""

FILES["06-meta-help-center-customize-personality-and-memories.md"] = f"""---
source_url: https://www.meta.com/help/superintelligence/995796179982326/
publisher: Meta（官方帮助中心）
published_at: 未标注
evidence_grade: A（若取得原文）／本次未取得
fetched_at: 抓取失败 2026-11-29
status: BLOCKED
---

# 【抓取失败记录】自定义人格与记忆（官方帮助中心）

## 抓取过程与结果
| 方式 | 结果 |
|---|---|
| `web_fetch` 工具 | `HTTP 404 failed to fetch URL`（抓取代理拒绝该域名） |
| `pwsh` + `Invoke-WebRequest`（Chrome UA + 完整 Accept/Accept-Language） | `400 Bad Request` |
| `curl.exe` 直连（多种 UA / HTTP 版本） | 返回码 `000`（连接层被挡） |

结论：meta.com 帮助中心在本环境下**无法直接取原文**，属已知且已记录的资料缺口，非"无此页面"。

## 替代证据（页面内容已被多方转述）
- `03`（agentwikis privacy-and-data-controls）转述了本页与 `2225571704857152` 的入口路径与开关项。
- `01` 的三文件表（Memory.md / Soul.md / Identity.md）即源自这两页。
- 官方新闻稿 `08` 与泄露文档 `12`–`18` 提供了机制层面的独立佐证。

## 建议补录方式（留待有人手时执行）
1. 任意可访问 meta.com 的浏览器/网络环境打开上述 URL，Ctrl+S 存 HTML，落到 `raw_html/`；
2. 或使用已登录 Meta 账号的移动端 App 内帮助页截图；
3. 取到后把本文件改写为正常来源卡并升为 A 级。**不要**用搜索摘要冒充原文。
"""

FILES["07-meta-help-center-manage-your-muse-data.md"] = f"""---
source_url: https://www.meta.com/help/superintelligence/2225571704857152/
publisher: Meta（官方帮助中心）
published_at: 未标注
evidence_grade: A（若取得原文）／本次未取得
fetched_at: 抓取失败 2026-11-29
status: BLOCKED
---

# 【抓取失败记录】管理你的 Muse 数据（官方帮助中心）

## 结果
同 `06`：`web_fetch` 404、`Invoke-WebRequest` 400、`curl` 000。原文未取得。

## 已被转述的关键内容（供后续核对）
- 记忆编辑入口、Soul/Identity 编辑入口；
- Reset Muse（不可逆）、Download your Muse data；
- Import memory（`.zip` ≤ 100 MB）；
- 训练开关默认开启及其位置（Settings → Data controls）。

以上细节在本档案中由 `03`、`09`（泄露 `docs/data-handling.md`）双源支撑。

## 缺口处理原则
两页官方帮助中心缺席后，本档案对"记忆架构"的定级策略是：
- **产品层行为**（有哪些文件、能不能编辑、能不能导入导出、能不能 forget）→ 以泄露文档 + 多家媒体交叉印证，定 **B**；
- **模型/能力层主张**（Active Memory 等）→ 以官方新闻稿为准，定 **A**；
- 任何只有单一来源的细节 → 明确标注 **未证实**。
"""

FILES["08-meta-official-launch-and-active-memory.md"] = f"""---
source_url: https://about.fb.com/news/2026/09/introducing-muse-personal-ai-agent/ ; https://introducing.muse.ai/ ; https://research.meta.ai/blog/muse-wonder
publisher: Meta（Newsroom / 产品站 / Meta Research）
published_at: 2026-09-08（发布）；2026-10-12（Muse Wonder 系列）
evidence_grade: A
fetched_at: {FETCHED}
---

# 官方一手：Muse 发布与 "Active Memory"

## 发布事实（about.fb.com，2026-09-08）
- Muse 是 Meta 的个人 AI agent，聊天式交互，App + WhatsApp 入口；首发美国/加拿大。
- 官方定位：主动推进目标、给建议、"像给人发消息一样"。
- 首发由 **Muse Spark** 驱动。

## 设计说明（introducing.muse.ai，2026-09-08，Mona Sarantakos & Christine Awad）
- 明确写入"**跨对话保留记忆**"与"用户可读、可编辑 Memory 文件"——这是**官方**对记忆可编辑性的直接确认。
- 与 VM 隔离、skills、connectors 一并作为设计支柱叙述。

## Active Memory（research.meta.ai/blog/muse-wonder，2026-10-12）
原文定义（重要，逐字）：
> "We call this Active Memory: carrying important context about you across conversations and actively retrieving the details relevant to the task at hand."

配套的 **Active Focus**（持续推进目标）；同篇称 Muse Wonder / Muse Wonder Full 在"personal and professional agents, memory, and coding"基准上 SOTA。

## 定级说明
- "有记忆、跨对话、可读可编辑、模型侧称之为 Active Memory" → **A 级已证实**。
- "Active Memory 在消费端 App 里以何种具体机制落地（检索时机、写入时机）" → 官方稿**未给实现细节**，本档案的机制部分来自 B 级泄露文档，需分开引用。
"""

FILES["09-meta-research-security-and-safety.md"] = f"""---
source_url: https://research.meta.ai/blog/security-and-safety-for-ai-agents-our-approach-with-muse
publisher: Meta Research
published_at: 2026-09（随发布）
evidence_grade: A
fetched_at: {FETCHED}
---

# 官方一手：Muse 的安全与隔离设计（含内部代号确认）

## 关键事实
1. **内部代号 Hatch 首次被官方文本确认**：脚注写明 "Hatch is our internal name for Muse in the codebase"。→ 后续所有"Hatch 二进制/文档"来源的可信度因此上升。
2. Secure VM 架构：每用户隔离云 Linux；runtime cell（`systemd-nspawn`）+ cell 外特权组件；Sentinel 作为唯一权限裁决点；出网 L4/L7 检查；凭据代持（credential surrogation）；被污染的流量走 eBPF 标记。
3. 独立 Postgres（记忆索引所在）、推理代理、遥测代理与 cell 分离。
4. 威胁模型覆盖 prompt injection、数据外泄、跨用户隔离。

## 对记忆系统的意义
- 解释了"为什么记忆文件是明文 Markdown 但索引在 cell 外库"：可读性给用户，检索性能与一致性给基础设施。
- "跨用户记忆隔离"有官方承诺（"You have no access to other users' conversations, memories, or files."，另见 `12` 的 data-handling 文档）。
"""

FILES["10-theverge-6-8gb-filesystem.md"] = f"""---
source_url: https://www.theverge.com/ai-artificial-intelligence/1000222/meta-muse-ai-filesystem
publisher: The Verge（Terrence O'Brien）
published_at: 2026-09-24
evidence_grade: B
fetched_at: {FETCHED}
---

# The Verge：让 Muse 打包自己的根文件系统（6.8 GB）

## 报道要点
1. 开发者 **Peter James** 与 **Jonny L. Saunders** 用普通聊天指令诱导 Muse 把根文件系统打包导出。
2. 得到的是**纯文本**的 Markdown / JSON 结构；**记忆以明文 Markdown 存储**。
3. James 称存在**每晚的 "dream" 回顾**任务（与后来的泄露文档、TIME 报道一致）。
4. Saunders 评价："几乎没有 prompt injection 抵抗力"。
5. Meta 发言人 **Daniel Roberts** 否认这是安全突破；Nat Friedman 称其为"预期行为"；David Singleton 的说法是"云上的一台免费电脑"。

## 为何是第一手之外的次强证据
- 它独立于泄露文档树，却给出**同样的三个机制**：明文 Markdown 记忆、夜间 dream、可整体导出。
- 因此本档案把"Markdown 记忆 + 夜间 dream"从"泄露文档孤证"提升为 **B（多源互证）**。
"""

FILES["11-openclawdatabase-walkthrough.md"] = f"""---
source_url: https://openclawdatabase.com/news/videos/2026-10-09-meta-muse-setup-walkthrough-gmail-calendar-browser-soul-memory/
publisher: openclawdatabase.com（Allie K. Miller 上手视频的文字版）
published_at: 2026-10-09
evidence_grade: C（演示观察，无原文引用）
fetched_at: {FETCHED}
---

# 上手演示：Soul 与 Memory 在客户端长什么样

## 观察
1. **Soul ≈ 系统指令层**（人格、语气、风格），**Memory ≈ 关于用户的事实与偏好**——两者在 UI 上被明确区分。
2. 头像旁的"指纹"图标分别对应 Soul 与 Memory（可点开查看）。
3. 主对话 + 副聊天（side chat）结构：副聊天按话题分，记忆仍是同一份。

## 定级理由
- 属于"看别人操作"级别的证据（C），但第 3 点与泄露文档 `docs/client-surfaces.md`（见 `18`）、以及知乎拆解（见 `26`）一致，可作旁证。
- UI 图标细节随版本变化，不作为稳定事实引用。
"""

FILES["12-leaked-docs-memory-md-and-system-prompt.md"] = f"""---
source_url: https://github.com/asgeirtj/system_prompts_leaks （分支 main，路径 Meta/muse-agent/system_prompt.md）
publisher: 匿名逆向者镜像的 Meta/muse-agent 运行手册（Meta 未逐字确认，但 Verge/WIRED/TIME/Qiita 多处独立取证）
published_at: 仓库持续更新；本次镜像 2026-11（文档内提及"年は 2026"）
evidence_grade: B
fetched_at: {FETCHED}
local_copy: raw_html/muse-agent/system_prompt.md（73,424 B）
---

# 系统提示词中的记忆条款（原始措辞）

## §Memory（约 L126–137）
- "Retain what matters in `~/MEMORY.md` as you learn it, **before you respond**." → **会话内即时写入**，不是等夜间任务。
- 记忆 = 持久理解（durable understanding），**不是**逐字转录/日志。
- 冲突处理：先检索记忆 + 读 `MEMORY.md` 再回答。
- 检索工具：`muse.memory_search`（语义检索）、`memory_get`（窗口读取）、`memory_explain`（**给出处、替换链、置信度**）。
- 关键免责句："Memory notes can be written automatically in the background, so before you say what is or is not saved, **check memory**." → 官方承认**后台写入**会与前台认知错位。

## §The User's Relationships（约 L140–149）
- 人物/群组页在 `~/memory/people/`、`~/memory/groups/`，每个目录的 `INDEX.md` 列全部文件。
- "**An index of some of those people and groups is injected into your context**" → **索引注入 + 按需读文件**的混合读取模式（不是把全部档案塞进上下文）。
- `~/USER.md` 描述用户本人（与"他人档案"分开）。
- 有一条"不做令人毛骨悚然之事"（no surprises）的行为约束。

## §Filesystem（L401–429）中与记忆相关的目录定义
- `~/memory/`：记忆树。`bank/` 与 `index/` **由 runtime 管理，agent 只读不可改**。
- `~/memory/people/`、`~/memory/groups/`：关系图谱，`INDEX.md` 为全量清单；可用 `ls`/`grep` 找索引行外的昵称。
- 记忆的写入方式是**文件编辑**（`muse.write`/`muse.edit`），不存在"专用写入工具"。

## 引用时的注意
这是泄露文本，属于 B 级。引用时保持"文档这么写"的口径，不要表述为"Meta 官方声明"。
"""

FILES["13-leaked-docs-self-improvement-jobs.md"] = f"""---
source_url: https://github.com/asgeirtj/system_prompts_leaks （Meta/muse-agent/docs/self_improvement.md）
publisher: 同上（泄露运行手册）
published_at: 同上
evidence_grade: B
fetched_at: {FETCHED}
local_copy: raw_html/muse-agent/docs__self_improvement.md
---

# 后台自我改进任务表（记忆写入的真正调度表）

| 任务 | 频率 | 写入位置 | 说明 |
|---|---|---|---|
| **Memory upkeep** | **每小时（有新信号时）** | `~/MEMORY.md` + `~/memory/` 日期笔记 | 新对话合并进 `MEMORY.md`；**新主张覆盖（supersede）旧主张**；日期笔记保留完整轨迹；明确"这不替代你（agent）在会话中的记忆记账" |
| **Relationships** | **每小时** | `~/memory/people/`、`~/memory/groups/` | 每人/每群一页，含事实、历史、关系；按亲密度排序；"编造细节比空页更糟" |
| **Idea curation** | 每天 | 数据库 / Ideas 面板 | 生成与淘汰想法卡 |
| **Studying** | 每天（夜间） | 目标相关 | 有时会提出"用户暗示但未明说的目标" |
| **Dreaming** | **每晚** | `~/dreams/` | 回顾近期对话："什么奏效、什么破裂、这位用户正在成为谁"；写修订线程与"该如何行动"的综合篇 |
| **Skill review** | 每天 | `~/workspace/custom-skills/` | 产出 `skill.yaml`，标记为 learned |
| **Quiet-moment pass** | 一次实质对话静默后（每天至多几次） | — | 静默补记 |

## 关键判读
1. **写入是"双通道"**：会话内（响应前写 `MEMORY.md`）+ 后台每小时合并。这是本档案对"何时写"最硬的答案。
2. **覆盖语义**：新主张 supersede 旧主张，旧痕迹留在日期笔记里 → 解释了"删除≠遗忘"为何成立。
3. **每晚 dream 是独立产物**（`~/dreams/`），不是记忆本体，但它会反向影响行为（`ALIGNMENT_SYNTHESIS.md`）。
4. 各任务是否"每次都调 LLM"、"是否对所有账号开启" → **未证实**（Qiita 亦明确列为未解项，见 `20`）。
"""

FILES["14-leaked-docs-standing-files-and-bank.md"] = f"""---
source_url: https://github.com/asgeirtj/system_prompts_leaks （Meta/muse-agent/ 根目录常设文件 + docs/memory.md）
publisher: 同上
published_at: 同上
evidence_grade: B
fetched_at: {FETCHED}
local_copy: raw_html/muse-agent/MEMORY.md, USER.md, SOUL.md, IDENTITY.md, AGENTS.md, TOOLS.md, HEARTBEAT.md, PROACTIVE_PREFERENCES.md, memory__bank__*.md
---

# 常设文件清单与内容（记忆的"每轮注入层"）

## 每次注入上下文的常设文件（standing files）
| 文件 | 作用 | 观测到的实际内容 |
|---|---|---|
| `MEMORY.md` | 长期记忆本体 | 9 行骨架，三节：`## Facts`、`## Preferences`、`## Commitments`；头注："Keep it tight: promote what lasts here, and leave raw day-to-day detail in your daily notes." |
| `USER.md` | 用户本人画像 | 字段：Name / What to call them / Timezone / Notes + `## Context`；该 dump 里预填 `Name: Ásgeir`（说明 dump 来自真实用户会话） |
| `SOUL.md` | 人格与语气 | "You're not a chatbot. You're becoming someone."；"If you change this file, tell the user." |
| `IDENTITY.md` | 名字/角色/气质/emoji | 四字段模板 |
| `AGENTS.md` | 稳定工作约定 | 明确声明"不关于用户…不是你的性格" |
| `TOOLS.md` | 本地环境备忘 | 本机工具笔记 |
| `HEARTBEAT.md` | 周期性自检清单 | 每行一条 |
| `PROACTIVE_PREFERENCES.md` | 主动打扰偏好 | Tell me about / Never tell me about / When / How；要求"发消息前读完整文件" |

## `~/memory/bank/`（runtime 管理的三级蒸馏）
- `experience.md` —— 情节记忆（episodic）的蒸馏
- `opinions.md` —— 稳定的偏好与价值判断
- `world.md` —— 关于世界与用户处境的持久事实

## 判读
- `MEMORY.md` 极短（三节骨架）说明设计取向：**长期记忆是"提纯后的结论"，细节留在日期笔记**。
- `bank/` + `index/` 由 runtime 管理且 agent 不可直接编辑（见 `12` §Filesystem L414）→ 存在"非人编辑"的记忆派生层。
- `PROACTIVE_PREFERENCES.md` 是"记忆如何驱动主动行为"的接口文件。
"""

for name, body in FILES.items():
    p = os.path.join(OUT, name)
    with io.open(p, "w", encoding="utf-8", newline="\n") as f:
        f.write(body)
    print("WROTE", name, len(body))
print("total", len(FILES))
