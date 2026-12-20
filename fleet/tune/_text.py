"""文本规范化、相似度、token 粗估与证据脱敏（纯函数，无 IO）。"""
from __future__ import annotations

import hashlib
import math
import re
import unicodedata

from ._common import ApplyError  # noqa: F401  (re-export convenience)

__all__ = [
    "decode_text",
    "canonical_line",
    "normalize_match",
    "char_bigrams",
    "bigram_similarity",
    "estimate_tokens",
    "sha256_text",
    "redact_evidence",
    "truncate_text",
]

_HTML_TAG_RE = re.compile(r"<[^>]*>")
_EMPHASIS_RE = re.compile(r"[`*_~>#]")


def decode_text(data: str | bytes | bytearray) -> str:
    """把文本/字节解码为 str；非法 UTF-8 字节用替换符，不抛异常。"""
    if isinstance(data, str):
        return data
    if isinstance(data, (bytes, bytearray)):
        return bytes(data).decode("utf-8", errors="replace")
    raise TypeError(f"需要 str 或 bytes，收到 {type(data).__name__}")


def canonical_line(line: str) -> str:
    """去 markdown 标记/空白/大小写后的规范行（用于完全重复判定）。

    - 去掉 HTML 标签/注释、列表前缀、checkbox、强调符号 ``* _ ` ~ #``；
    - 去空白、转小写、去尾部句读。保留中文标点等正文符号。
    """
    s = str(line).strip().lower()
    s = _HTML_TAG_RE.sub("", s)
    s = re.sub(r"^[\s>\-*+#]+", "", s)
    s = re.sub(r"^\d+[.)、]\s*", "", s)
    s = re.sub(r"^\[[ xX]\]\s*", "", s)
    s = _EMPHASIS_RE.sub("", s)
    s = re.sub(r"\s+", "", s)
    s = s.strip("。.;；,，")
    return s


def normalize_match(text: str) -> str:
    """更激进的匹配规范化：只保留字母（含中文）与数字，全部小写。

    用于字符 bigram 相似度、包含关系判断与候选 hash；对空格、标点、markdown
    标记变化不敏感。
    """
    s = canonical_line(text)
    return "".join(ch for ch in s if unicodedata.category(ch)[0] in ("L", "N"))


def char_bigrams(normalized: str) -> set[str]:
    """字符 bigram 集合；单字符时退化为自身。"""
    if not normalized:
        return set()
    if len(normalized) == 1:
        return {normalized}
    return {normalized[i : i + 2] for i in range(len(normalized) - 1)}


def bigram_similarity(a: str, b: str, *, normalized: bool = False) -> float:
    """Dice 系数（字符 bigram 集合），范围 0..1。"""
    na = a if normalized else normalize_match(a)
    nb = b if normalized else normalize_match(b)
    if not na or not nb:
        return 0.0
    if na == nb:
        return 1.0
    if len(na) < 2 or len(nb) < 2:
        return 0.0
    ga = char_bigrams(na)
    gb = char_bigrams(nb)
    if not ga or not gb:
        return 0.0
    return 2.0 * len(ga & gb) / (len(ga) + len(gb))


_CJK_RE = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff\u3040-\u30ff\uac00-\ud7af]")


def estimate_tokens(text: str) -> int:
    """粗略 token 估算：CJK 字符按 1 token，其余按 4 字符 1 token。

    只用于趋势判断，不等同于任何具体模型的分词器。
    """
    if not text:
        return 0
    cjk = len(_CJK_RE.findall(text))
    other = max(0, len(text) - cjk)
    return cjk + int(math.ceil(other / 4.0))


def sha256_text(text: str) -> str:
    """UTF-8 文本的 sha256 十六进制摘要。"""
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


_REDACTIONS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"(?i)\b(authorization|bearer)\s+[A-Za-z0-9._~+/=-]{8,}"), r"\1 [REDACTED]"),
    (re.compile(r"(?i)\b(sk-[A-Za-z0-9_-]{8,}|gh[pousr]_[A-Za-z0-9]{8,}|xox[baprs]-[A-Za-z0-9-]{8,})"), "[REDACTED]"),
    (
        re.compile(r"(?i)\b(token|password|passwd|secret|cookie|api[_-]?key|session|authorization)\b\s*[:=：]\s*[^\s,;，；]+"),
        r"\1=[REDACTED]",
    ),
    (re.compile(r"\b[0-9a-fA-F]{32,}\b"), "[HEX-REDACTED]"),
    (re.compile(r"\b[A-Za-z0-9_-]{40,}\b"), "[LONG-REDACTED]"),
    (re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+"), "[EMAIL-REDACTED]"),
)


def redact_evidence(text: str, limit: int = 90) -> str:
    """把一行原文压成简短脱敏摘要：去多余空白、遮蔽常见密钥形态、超长截断。"""
    s = re.sub(r"\s+", " ", str(text)).strip()
    for pattern, replacement in _REDACTIONS:
        s = pattern.sub(replacement, s)
    if limit > 0 and len(s) > limit:
        s = s[: limit - 1].rstrip() + "…"
    return s


def truncate_text(text: str, limit: int = 200) -> str:
    """截断文本并加省略号（用于 skipped/摘要，不用于权威存储）。"""
    s = re.sub(r"\s+", " ", str(text)).strip()
    if limit > 0 and len(s) > limit:
        return s[: limit - 1].rstrip() + "…"
    return s
