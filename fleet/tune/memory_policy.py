"""记忆预算、阈值与废弃引用规则。

所有数值都是经验默认值，可在此集中修改，或通过 ``MemoryPolicy`` 实例 / CLI
参数覆盖。字节阈值按 UTF-8 编码后的字节数计算（中文通常 3 字节/字）。
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any, Iterable, Mapping, Sequence

__all__ = [
    "STANDING_FILES",
    "DEFAULT_FILE_BUDGETS",
    "MEMORY_WARN",
    "MEMORY_HARD",
    "STANDING_WARN",
    "STANDING_HARD",
    "MemoryPolicy",
    "StalePattern",
    "BUILTIN_STALE_PATTERNS_PATH",
    "load_stale_patterns",
    "normalize_stale_patterns",
]

_REPO_ROOT = Path(__file__).resolve().parent.parent.parent
L1_BLOCKS_DIR = _REPO_ROOT / "L1-memory" / "blocks"

# 站立文件：每轮注入上下文的家目录文件。顺序与文档/平台约定一致。
STANDING_FILES: tuple[str, ...] = (
    "MEMORY.md",
    "AGENTS.md",
    "USER.md",
    "SOUL.md",
    "IDENTITY.md",
    "PROACTIVE_PREFERENCES.md",
    "TOOLS.md",
    "HEARTBEAT.md",
)

MEMORY_WARN = 8000
MEMORY_HARD = 16000
STANDING_WARN = 20000
STANDING_HARD = 32000
DEFAULT_WARN = 4000
DEFAULT_HARD = 8000

#: 单文件 warn/hard 字节预算（不在表内的根级文件用 default_warn/default_hard）
DEFAULT_FILE_BUDGETS: dict[str, tuple[int, int]] = {
    "MEMORY.md": (MEMORY_WARN, MEMORY_HARD),
    "AGENTS.md": (6000, 12000),
    "SOUL.md": (3000, 6000),
    "USER.md": (3000, 6000),
    "IDENTITY.md": (1500, 3000),
    "PROACTIVE_PREFERENCES.md": (1200, 2500),
}


@dataclass
class MemoryPolicy:
    """记忆审计/蒸馏/回写的可配置策略。

    可直接构造后改字段，或用 ``with_budgets`` 生成新实例。默认：

    - MEMORY.md 8000/16000、AGENTS.md 6000/12000、SOUL.md 3000/6000、
      USER.md 3000/6000、IDENTITY.md 1500/3000、
      PROACTIVE_PREFERENCES.md 1200/2500、其它根级文件 4000/8000；
    - 站立文件合计 20000/32000；
    - 每日笔记超过 14 天仅提示归档；
    - 规范长度 >= 24 的行参与重复检测，近重复 bigram Dice >= 0.85；
    - 超长行 > 500 字符；候选 > 400 字符建议下沉 Detail Files；
    - 旧完成细节 >= 14 天且行 >= 60 字符时给 info 提示；
    - 蒸馏与 MEMORY 已有行的相似度阈值 0.72。
    """

    file_budgets: dict[str, tuple[int, int]] = field(default_factory=lambda: dict(DEFAULT_FILE_BUDGETS))
    default_warn: int = DEFAULT_WARN
    default_hard: int = DEFAULT_HARD
    standing_warn: int = STANDING_WARN
    standing_hard: int = STANDING_HARD
    note_max_age_days: int = 14
    duplicate_min_chars: int = 24
    duplicate_similarity: float = 0.85
    long_line_chars: int = 500
    detail_chars: int = 400
    detail_min_age_days: int = 14
    detail_min_line_chars: int = 60
    distill_similarity: float = 0.72
    distill_match_min_chars: int = 12
    containment_min_ratio: float = 0.5
    max_skipped: int = 200
    max_detail_hints: int = 25

    def budget_for(self, path: str) -> tuple[int, int]:
        """根级站立文件的 warn/hard 字节阈值；未知文件用默认值。"""
        name = str(path).replace("\\", "/").rsplit("/", 1)[-1]
        if name in self.file_budgets:
            warn, hard = self.file_budgets[name]
            return int(warn), int(hard)
        return int(self.default_warn), int(self.default_hard)

    def with_budgets(
        self,
        *,
        memory_warn: int | None = None,
        memory_hard: int | None = None,
        standing_warn: int | None = None,
        standing_hard: int | None = None,
        note_max_age_days: int | None = None,
    ) -> "MemoryPolicy":
        """返回覆盖部分预算后的新策略（不改原实例）。"""
        budgets = dict(self.file_budgets)
        old_warn, old_hard = budgets.get("MEMORY.md", (MEMORY_WARN, MEMORY_HARD))
        new_mw = old_warn if memory_warn is None else int(memory_warn)
        new_mh = old_hard if memory_hard is None else int(memory_hard)
        if new_mw < 0 or new_mh < 0 or new_mw > new_mh:
            raise ValueError("预算必须满足 0 <= warn <= hard")
        budgets["MEMORY.md"] = (new_mw, new_mh)
        sw = self.standing_warn if standing_warn is None else int(standing_warn)
        sh = self.standing_hard if standing_hard is None else int(standing_hard)
        if sw < 0 or sh < 0 or sw > sh:
            raise ValueError("站立文件合计预算必须满足 0 <= warn <= hard")
        age = self.note_max_age_days if note_max_age_days is None else int(note_max_age_days)
        if age < 0:
            raise ValueError("note_max_age_days 不能为负")
        return replace(
            self,
            file_budgets=budgets,
            standing_warn=sw,
            standing_hard=sh,
            note_max_age_days=age,
        )

    def to_dict(self) -> dict[str, Any]:
        """用于 JSON 报告的策略摘要。"""
        return {
            "file_budgets": {k: [v[0], v[1]] for k, v in sorted(self.file_budgets.items())},
            "default_warn": self.default_warn,
            "default_hard": self.default_hard,
            "standing_warn": self.standing_warn,
            "standing_hard": self.standing_hard,
            "note_max_age_days": self.note_max_age_days,
            "duplicate_min_chars": self.duplicate_min_chars,
            "duplicate_similarity": self.duplicate_similarity,
            "long_line_chars": self.long_line_chars,
            "detail_chars": self.detail_chars,
            "distill_similarity": self.distill_similarity,
            "containment_min_ratio": self.containment_min_ratio,
        }


# --------------------------------------------------------------------------- 废弃引用

BUILTIN_STALE_PATTERNS_PATH = Path(__file__).resolve().with_name("stale_patterns.json")


@dataclass(frozen=True)
class StalePattern:
    """一条废弃/失效引用规则。``pattern`` 是正则，匹配时忽略大小写。"""

    id: str
    pattern: str
    replacement: str = ""
    message: str = ""

    def to_dict(self) -> dict[str, str]:
        return {
            "id": self.id,
            "pattern": self.pattern,
            "replacement": self.replacement,
            "message": self.message,
        }


def load_stale_patterns(path: Path | str | None = None, *, extra: Iterable[Any] | None = None) -> list[StalePattern]:
    """从 JSON 加载废弃引用规则（默认内置 ``stale_patterns.json``），可追加 extra。

    JSON 结构：``{"patterns": [{"id", "pattern", "replacement", "message"}]}``。
    非法正则/缺字段会抛 ValueError，避免静默漏检。
    """
    source = Path(path) if path is not None else BUILTIN_STALE_PATTERNS_PATH
    data = json.loads(source.read_text(encoding="utf-8"))
    raw = data.get("patterns") if isinstance(data, Mapping) else data
    if not isinstance(raw, list):
        raise ValueError(f"废弃引用规则文件格式错误: {source}")
    patterns = list(normalize_stale_patterns(raw, validate=True))
    if extra is not None:
        patterns.extend(normalize_stale_patterns(extra, validate=True))
    return patterns


def normalize_stale_patterns(
    patterns: Iterable[Any] | Mapping[str, Any] | None = None,
    *,
    validate: bool = True,
) -> list[StalePattern]:
    """把 None/内置/JSON 列表/StalePattern 列表规整为 StalePattern 列表。"""
    if patterns is None:
        return load_stale_patterns()
    if isinstance(patterns, Mapping):
        raw: Sequence[Any] = patterns.get("patterns", [])  # type: ignore[assignment]
    else:
        raw = list(patterns)
    out: list[StalePattern] = []
    for item in raw:
        if isinstance(item, StalePattern):
            pat = item
        elif isinstance(item, Mapping):
            pattern = item.get("pattern")
            if not isinstance(pattern, str) or not pattern:
                raise ValueError(f"废弃引用规则缺少 pattern: {item!r}")
            pat = StalePattern(
                id=str(item.get("id") or pattern),
                pattern=pattern,
                replacement=str(item.get("replacement") or ""),
                message=str(item.get("message") or ""),
            )
        else:
            raise ValueError(f"不支持的废弃引用规则: {item!r}")
        if validate:
            try:
                re.compile(pat.pattern)
            except re.error as exc:
                raise ValueError(f"废弃引用规则正则非法 ({pat.id}): {exc}") from exc
        out.append(pat)
    return out
