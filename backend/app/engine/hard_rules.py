from __future__ import annotations

from bisect import bisect_right
from collections import Counter, defaultdict
from dataclasses import dataclass
import re
from typing import Any

from app.engine.builtin_data import BUILTIN_UNIT_RULES
from app.engine.standard_prefixes import STANDARD_CODE_PREFIXES
from app.models.schemas import DocumentBlock, DraftIssue

DEFAULT_ENABLED_RULES: dict[str, bool] = {
    "numbering_and_refs": True,
    "term_consistency": True,
    "undefined_acronym": False,
    "unit_casing": True,
    "punctuation_and_width": True,
}

# ---------------------------------------------------------------------------
# Shared regexes & static sets
# ---------------------------------------------------------------------------

_HAS_CJK_RE = re.compile(r"[\u4e00-\u9fff]")
_CJK_CHAR_RE = re.compile(r"[\u4e00-\u9fff]")
_ZH_CLOSING_PUNCT = frozenset("”）》】」』")
_ZH_CONTEXT_PUNCT = frozenset("，。；：、！？（）《》【】“”‘’「」『』")

# Inline code, URLs, emails, and Windows file paths excluded from prose checks.
_INLINE_CODE_RE = re.compile(r"`[^`\n]+`")
_URL_RE = re.compile(
    r"(?:https?|ftp)://[^\s\u4e00-\u9fff（）()【】《》，。；、\"'<>]+"
    r"|(?<![A-Za-z0-9_])www\.[^\s\u4e00-\u9fff（）()【】《》，。；、\"'<>]+"
)
_EMAIL_RE = re.compile(
    r"(?<![A-Za-z0-9._%+-])[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}(?![A-Za-z0-9.-])"
)
_WIN_PATH_RE = re.compile(r"(?<![A-Za-z0-9_])[A-Za-z]:\\[^\s\u4e00-\u9fff]+")

# Numeric/formatted patterns excluded from ASCII-punctuation-in-Chinese checks.
_TIMESTAMP_RE = re.compile(r"(?<!\d)\d{1,2}:\d{2}(?::\d{2})?(?!\d)")
_RATIO_RE = re.compile(r"(?<![A-Za-z0-9.])\d+(?:\.\d+)?:\d+(?:\.\d+)?(?![A-Za-z0-9.])")
_THOUSANDS_RE = re.compile(r"(?<!\d)\d{1,3}(?:,\d{3})+(?!\d)")
_IPV6_RE = re.compile(r"(?<![A-Za-z0-9:])(?:[0-9A-Fa-f]{0,4}:){2,7}[0-9A-Fa-f]{0,4}(?![A-Za-z0-9:])")
_MD_LINK_TARGET_RE = re.compile(r"(?<=\])\([^)\n]+\)")

# Heading patterns
_CN_CHAPTER_STRICT_RE = re.compile(r"^第\s*([0-9]+|[一二三四五六七八九十百零]+)\s*章(?:\s+|$|[:：])")
_CN_CHAPTER_HEADING_RE = re.compile(
    r"^第\s*([0-9]+|[一二三四五六七八九十百零]+)\s*章(?=\s|$|[:：]|[\u4e00-\u9fff])"
)
_CN_SECTION_HEADING_RE = re.compile(
    r"^第\s*([0-9]+|[一二三四五六七八九十百零]+)\s*节(?=\s|$|[:：]|[\u4e00-\u9fff])"
)
_EN_CHAPTER_RE = re.compile(r"^Chapter\s+(\d+)(?:\s+|$|[:：.])", re.IGNORECASE)
_APPENDIX_STRICT_RE = re.compile(
    r"^(?:附录\s*([A-Za-z])|Appendix\s+([A-Za-z]))(?:\s+|$|[:：.])",
    re.IGNORECASE,
)
_APPENDIX_HEADING_RE = re.compile(
    r"^(?:附录\s*([A-Za-z])|Appendix\s+([A-Za-z]))(?:\s+|$|[:：.]|[\u4e00-\u9fff])",
    re.IGNORECASE,
)
_BACKMATTER_HEADING_RE = re.compile(
    r"^(?:参考文献|致谢|鸣谢|References|Acknowledgements?)\s*$",
    re.IGNORECASE,
)
_GLOSSARY_HEADING_RE = re.compile(
    r"(?:缩略语|缩写|术语与定义|术语表|名词解释|符号与缩略语|Abbreviations|Glossary)",
    re.IGNORECASE,
)
_AUTO_DECIMAL_PREFIX_RE = re.compile(r"^(\d+(?:\.\d+)*)[.、:：\s]*$")
_TEXT_DOTTED_HEADING_RE = re.compile(r"^(\d+(?:\.\d+)+)(?=[.、:：\s\u4e00-\u9fff]|$)")
_TEXT_SINGLE_HEADING_RE = re.compile(r"^(\d{1,2})(?:[.、:：]\s*|\s+)")
_CN_ENUM_HEADING_RE = re.compile(r"^([一二三四五六七八九十百]+)[、.．]")

# Shared number patterns for captions and cross-references:
# supports appendix-prefixed forms (e.g. A-1, A.1, A.1-2) and numeric forms (e.g. 1, 3-1, 2.1, 3.1-2).
_CAPTION_NUM_PAT = (
    r"(?:[A-Za-z][ \u00a0]*[-–—－−.][ \u00a0]*\d+(?:[ \u00a0]*[-–—－−.][ \u00a0]*\d+)?"
    r"|\d+(?:[ \u00a0]*[-–—－−.][ \u00a0]*\d+){0,2})"
)
_COMPOUND_NUM_PAT = (
    r"(?:[A-Za-z][ \u00a0]*[-–—－−.][ \u00a0]*\d+(?:[ \u00a0]*[-–—－−.][ \u00a0]*\d+)?"
    r"|\d+[ \u00a0]*[-–—－−.][ \u00a0]*\d+(?:[ \u00a0]*[-–—－−.][ \u00a0]*\d+)?)"
)

# Caption patterns (at line start)
_CAPTION_WS_COLLAPSE_RE = re.compile(r"[ \t\u00a0\u3000]+")
_ZH_CAPTION_RE = re.compile(
    rf"^[ \t\u00a0\u3000]*((?:附图|附表|图|表)[ \u00a0]*({_CAPTION_NUM_PAT}))"
    r"(?=$|[\s:：、.．\u4e00-\u9fff（(])(.*)$"
)
_EN_CAPTION_RE = re.compile(
    rf"^[ \t\u00a0\u3000]*((?:Figure|Fig\.?|Table)[ \u00a0]+({_CAPTION_NUM_PAT}))(?=$|[\s:：.])(.*)$",
    re.IGNORECASE,
)
# Single-character prepositions/classifiers that indicate body prose ONLY when directly
# attached to the caption number with no intervening whitespace/colon/pause
# (e.g. "图2.2-1中展示了...", "表10.1-1个参数如下"), NOT when separated by space/tab
# before a real title (e.g. "图2.2-1  中核控制...", "表 10.1-1\t  个人使用的...").
_ZH_CAPTION_ATTACHED_NON_CAPTION_RE = re.compile(
    r"^(?:中|内|里|的|是|为|与|和|及|至|到|年|月|日|个|次|台|项|条|种|倍|万|亿)"
)
# Unambiguous finite prose-clause starters excluded even when adjacent to an image/table.
_ZH_CAPTION_STRONG_CLAUSE_RE = re.compile(
    r"^(?:所示|可见|可知|如下|如上|详见|见下|参见|"
    r"(?:显示|展示|表明|说明|列出|给出|反映|呈现|表示|描述|对比|统计|汇总|记录|汇报|总结|提供|包含|包括|体现|描绘|概括|采用|验证)[了着过]|"
    r"[中内里](?:所示|显示|展示|表明|说明|列出|给出|反映|呈现|表示|描述|对比|统计|汇总|记录|汇报|总结|提供|包含|包括|可见|可知|所述))"
)
# Broader predicate/clause starters excluded on plain paragraphs lacking structural caption signals.
_ZH_CAPTION_BODY_CLAUSE_RE = re.compile(
    r"^(?:所示|显示|展示|表明|说明|列出|给出|反映|呈现|可见|可知|如下|如上|"
    r"详见|见下|参见|表示|描述|对比|统计|汇总|记录|汇报|总结|提供|包含|包括|"
    r"分别|用于|体现|描绘|概括|采用|验证|"
    r"[中内里](?:所示|显示|展示|表明|说明|列出|给出|反映|呈现|表示|描述|对比|统计|汇总|记录|汇报|总结|提供|包含|包括|可见|可知|所述))"
)
_EN_CAPTION_BODY_VERB_RE = re.compile(
    r"^(?:shows?|illustrates?|depicts?|presents?|lists?|summarizes?|demonstrates?|"
    r"compares?|describes?|displays?|contains?|includes?|gives?|provides?|"
    r"is|are|was|were|can|will|may|and|to|through|in|of|from)\b",
    re.IGNORECASE,
)
_CONTINUED_CAPTION_RE = re.compile(
    r"(?:[（(]\s*续表?\s*[）)]|^续表?\b|[（(]\s*cont(?:inued|\.)?\s*[）)])",
    re.IGNORECASE,
)

# Cross-reference patterns (in body text)
# Tighten label-to-number whitespace to [ \u00a0] (forbidding \t and \n) so TOC/table
# columns like "15 附表\t90" or "Table\t90" never concatenate into false references.
_ZH_REF_RE = re.compile(
    rf"(?P<prefix>(?:详|参)?见|如|参照)?(?P<label>附?[图表])[ \u00a0]*"
    rf"(?P<num>{_CAPTION_NUM_PAT})(?![A-Za-z0-9_])"
)
_EN_REF_RE = re.compile(
    rf"(?<![A-Za-z0-9_])(?P<label>Figure|Fig\.?|Table)[ \u00a0]+"
    rf"(?P<num>{_CAPTION_NUM_PAT})(?![A-Za-z0-9_])",
    re.IGNORECASE,
)
_CHAINED_REF_RE = re.compile(
    rf"[ \u00a0]*(?P<sep>[、,和与及~～至到])[ \u00a0]*(?P<num>{_COMPOUND_NUM_PAT})"
    r"(?![A-Za-z0-9_])"
)
_REF_NUM_TRAILING_UNIT_RE = re.compile(r"^[ \t]*(?:年|月|日|个|次|台|项|条|种|倍|万|亿|%|\uff05|元|℃)")
_CHAINED_TRAILING_UNIT_RE = re.compile(
    r"^[ \t]*(?:节|章|款|页|秒|毫秒|微秒|分钟|小时|"
    r"年|月|日|个|次|台|套|项|条|种|倍|万|亿|%|\uff05|元|℃|"
    r"米|厘米|毫米|千米|克|千克|毫克|吨|伏|安|瓦|赫)"
)
_CHAINED_TRAILING_EN_UNIT_RE = re.compile(
    r"^[ \t]*(?:s|sec|seconds?|ms|us|ns|min|hr|hours?|hz|khz|mhz|ghz|"
    r"pa|kpa|mpa|gpa|w|kw|mw|v|mv|kv|a|ma|ka|db|dbm|kb|mb|gb|tb|"
    r"kbps|mbps|gbps|km|mm|cm|kg|mg|times?|x)\b",
    re.IGNORECASE,
)

# Preceding Chinese characters that form common non-reference compound nouns with 表 / 图.
_ZH_TABLE_COMPOUND_PREV = frozenset(
    "列链报仪代图水电气手钟外内发填建分库主从子副词字码数查星总照览录格单头间明示面现达情态演"
)
_ZH_FIGURE_COMPOUND_PREV = frozenset(
    "视试意地蓝截草原大小配插构程扑片形标像册库谱纸框线位矢热柱饼折散雷甘泳时序流类包部署拓架示理接电路平剖立三二全局缩略效果实景航拍"
)

# Term consistency & acronyms
_TERM_TOKEN_RE = re.compile(
    r"(?<![A-Za-z0-9_])"
    r"([A-Za-z][A-Za-z0-9]*(?:-[A-Za-z0-9]+)*(?:/[A-Za-z][A-Za-z0-9]*)?)"
    r"(?![A-Za-z0-9_])"
)
_ACRONYM_RE = re.compile(r"(?<![A-Za-z0-9_])([A-Z]{2,8})(?![A-Za-z0-9_])")
_PRECEDED_BY_NUMBER_RE = re.compile(
    r"(?<![A-Za-z0-9_])(?:\d+(?:\.\d+)?|[０-９]+(?:[．.][０-９]+)?)[ \t\u00a0]*$"
)
_FOLLOWED_BY_NUMBER_RE = re.compile(r"^\s*\.?\s*[A-Za-z]?\d")
_STRUCTURAL_EN_WORDS = frozenset({"figure", "fig", "table", "chapter", "section", "appendix"})
_EN_STOPWORDS = frozenset(
    {
        "the", "and", "for", "with", "from", "this", "that", "these", "those",
        "in", "on", "of", "to", "is", "are", "was", "were", "be", "been", "being",
        "by", "or", "as", "at", "it", "its", "an", "if", "no", "not", "all",
        "any", "can", "could", "may", "might", "must", "shall", "should", "will", "would",
        "has", "have", "had", "do", "does", "did", "but", "so", "than", "then",
        "into", "onto", "over", "under", "about", "after", "before", "between",
        "such", "each", "more", "most", "other", "some", "only", "also", "very",
        "new", "one", "two", "our", "out", "see", "set", "use", "used", "using",
        "via", "we", "you", "they", "their", "them", "when", "where", "which", "while",
        "note", "notes", "value", "values", "data", "system", "test", "tests",
        "result", "results", "error", "errors", "time", "state", "mode", "type",
        "item", "items", "list", "step", "steps", "part", "level", "index",
    }
)
_ROMAN_NUMERALS = frozenset({"II", "III", "IV", "VI", "VII", "VIII", "IX", "XI", "XII"})
_STANDARD_CODE_PREFIXES = STANDARD_CODE_PREFIXES
_STANDARD_CODE_SUFFIX_RE = re.compile(r"^(?:/[A-Z]+|-[A-Z])?\s*[-–—]?\s*\d+")

_ACRONYM_AFTER_PAREN_RE = re.compile(r"^\s*[（(]([^）)\n]{2,80})[）)]")
_ACRONYM_NON_DEF_PAREN_RE = re.compile(
    r"^(?:见|如|详见|参见|参照|注|例如|比如|可选|必填|默认|单位|第|图|表|[Vv]?\d)"
)
_ACRONYM_DEF_AFTER_RE = re.compile(r"^[，,\s]{0,3}(?:全称|简称|是指|即|意为|代表|指代)")
_ACRONYM_DEF_BEFORE_RE = re.compile(r"(?:简称|以下简称|英文简称|缩写)[为是：:\s“\"'（(]{0,6}$")

# Units
_UNIT_AFTER_NUMBER_RE = re.compile(
    r"(?<![A-Za-z0-9_])(?:\d+(?:\.\d+)?|[０-９]+(?:[．.][０-９]+)?)[ \t\u00a0]*([A-Za-z]+)(?![A-Za-z0-9_])"
)
_PH_PREFIX_RE = re.compile(
    r"(?<![A-Za-z0-9_])(ph|Ph|PH)(?=(?:值|\s*[=＝:：]\s*\d|\s+\d+(?:\.\d+)?))"
)
_TEMP_UNIT_MISCASED_RE = re.compile(
    r"(?<![A-Za-z0-9_])(?:\d+(?:\.\d+)?|[０-９]+(?:[．.][０-９]+)?)[ \t\u00a0]*(°c|ºc|oC|oc)(?![A-Za-z0-9_])"
)
_BITRATE_SLASH_UNITS = frozenset({"kb", "mb", "gb", "tb", "pb"})
_ALL_KNOWN_UNIT_TOKENS: frozenset[str] = (
    frozenset(BUILTIN_UNIT_RULES.keys())
    | frozenset(BUILTIN_UNIT_RULES.values())
    | frozenset(
        {
            "m", "s", "g", "A", "V", "W", "J", "N", "F", "H", "K", "L", "B",
            "Hz", "Pa", "Wh", "VA", "Ah", "dB", "kvar",
            "km", "mm", "cm", "nm", "kg", "mg", "ms", "ns", "ps",
            "kW", "MW", "GW", "mW", "kV", "MV", "mV", "kA", "MA", "mA",
            "kHz", "MHz", "GHz", "THz", "kPa", "MPa", "GPa", "hPa",
            "KB", "MB", "GB", "TB", "PB", "Kb", "Mb", "Gb", "Tb",
            "kbps", "Mbps", "Gbps", "Tbps", "kWh", "MWh", "GWh", "kVA", "MVA",
            "dBm", "dBi", "dBA", "mAh", "KiB", "MiB", "GiB", "TiB", "pH",
            "ppm", "ppb", "rpm", "fps", "bps", "px", "pt", "em", "rem",
        }
    )
)

# Punctuation & fullwidth digits
_ASCII_TO_ZH_PUNCT: dict[str, str] = {
    ",": "，",
    ";": "；",
    ":": "：",
    "?": "？",
    "!": "！",
    "(": "（",
    ")": "）",
}
_SHORT_ASCII_MARKER_RE = re.compile(r"^\s*(?:\d{1,3}|[a-zA-Z]|[ivxIVX]{1,4})\s*$")
_LIST_CLOSER_PREFIX_RE = re.compile(r"(?<![A-Za-z0-9\u4e00-\u9fff])(?:\d{1,2}|[a-zA-Z])$")
_BRACKET_PAIRS: dict[str, str] = {
    "（": "）",
    "(": ")",
    "《": "》",
    "【": "】",
    "[": "]",
    "「": "」",
    "『": "』",
    "“": "”",
    "‘": "’",
}
_CLOSER_TO_OPENER: dict[str, str] = {v: k for k, v in _BRACKET_PAIRS.items()}
_CROSS_WIDTH_PARTNERS: dict[str, str] = {
    "（": ")",
    "(": "）",
    "【": "]",
    "[": "】",
}
_FULLWIDTH_DIGITS_RE = re.compile(r"[０-９]+(?:．[０-９]+)?")
_SENTENCE_SPLIT_RE = re.compile(r"[。！？!?\n]+")

_CN_DIGIT_MAP: dict[str, int] = {
    "零": 0,
    "一": 1,
    "二": 2,
    "两": 2,
    "三": 3,
    "四": 4,
    "五": 5,
    "六": 6,
    "七": 7,
    "八": 8,
    "九": 9,
}
_CN_UNIT_MAP: dict[str, int] = {
    "十": 10,
    "百": 100,
    "千": 1000,
}


# ---------------------------------------------------------------------------
# Internal helpers
# ---------------------------------------------------------------------------


def _parse_chinese_int(raw: str) -> int | None:
    s = raw.strip()
    if not s:
        return None
    if s.isdigit():
        return int(s)
    total = 0
    current = 0
    for ch in s:
        if ch in _CN_DIGIT_MAP:
            current = _CN_DIGIT_MAP[ch]
        elif ch in _CN_UNIT_MAP:
            unit = _CN_UNIT_MAP[ch]
            if current == 0:
                current = 1
            total += current * unit
            current = 0
        else:
            return None
    total += current
    return total if total > 0 else None


def _is_fenced_code_block(text: str) -> bool:
    stripped = text.lstrip()
    return stripped.startswith("```") or stripped.startswith("~~~")


def _merge_spans(spans: list[tuple[int, int]]) -> list[tuple[int, int]]:
    if not spans:
        return []
    ordered = sorted(spans)
    merged: list[tuple[int, int]] = [ordered[0]]
    for start, end in ordered[1:]:
        prev_start, prev_end = merged[-1]
        if start <= prev_end:
            if end > prev_end:
                merged[-1] = (prev_start, end)
        else:
            merged.append((start, end))
    return merged


def _overlaps_merged(
    start: int,
    end: int,
    merged: list[tuple[int, int]],
    merged_starts: list[int],
) -> bool:
    if not merged or start >= end:
        return False
    idx = bisect_right(merged_starts, start)
    if idx > 0 and merged[idx - 1][1] > start:
        return True
    if idx < len(merged) and merged[idx][0] < end:
        return True
    return False


def _collect_code_url_spans(text: str) -> list[tuple[int, int]]:
    spans: list[tuple[int, int]] = []
    for pattern in (_INLINE_CODE_RE, _URL_RE, _EMAIL_RE, _WIN_PATH_RE):
        for match in pattern.finditer(text):
            s, e = match.span()
            if pattern is _URL_RE:
                # Trim trailing ASCII sentence punctuation that is not part of the URL.
                while e > s and text[e - 1] in ".,;:!?)":
                    if text[e - 1] == ")" and text[s:e].count("(") >= text[s:e].count(")"):
                        break
                    e -= 1
            if s < e:
                spans.append((s, e))
    return _merge_spans(spans)


def _collect_punct_numeric_spans(text: str) -> list[tuple[int, int]]:
    spans: list[tuple[int, int]] = []
    for pattern in (_TIMESTAMP_RE, _RATIO_RE, _THOUSANDS_RE, _IPV6_RE, _MD_LINK_TARGET_RE):
        for match in pattern.finditer(text):
            spans.append(match.span())
    return _merge_spans(spans)


def _protected_spans_for_block(block: DocumentBlock) -> list[tuple[int, int]]:
    return _merge_spans(
        [(ps.start, ps.end) for ps in block.protected_spans if ps.start < ps.end]
    )


def _normalize_ref_num(raw_num: str) -> str:
    cleaned = re.sub(r"\s+", "", raw_num)
    cleaned = re.sub(r"[–—－−]", "-", cleaned)
    if cleaned and cleaned[0].isalpha():
        cleaned = cleaned[0].upper() + cleaned[1:]
    return cleaned


def _split_caption_num(norm_num: str) -> tuple[str | None, str, int] | None:
    """Split a normalized caption number into ``(chapter, scope_key, seq)``.

    Examples:
        ``"3-1"`` -> ``("3", "3-", 1)``
        ``"2.1"`` -> ``("2", "2.", 1)``
        ``"3.1-2"`` -> ``("3", "3.1-", 2)``
        ``"A-1"`` -> ``("A", "A-", 1)``
        ``"1"`` -> ``(None, "", 1)``
    """
    m = re.match(r"^([A-Z]|\d+)([-.\s])(.+)$", norm_num)
    if not m:
        if norm_num.isdigit():
            val = int(norm_num)
            return (None, "", val) if val > 0 else None
        return None

    chapter = m.group(1)
    if chapter.isdigit() and int(chapter) <= 0:
        return None
    # Find the final separator before the sequence integer
    sep_match = re.match(r"^(.+[-.])(\d+)$", norm_num)
    if not sep_match:
        return None
    scope_key = sep_match.group(1)
    seq = int(sep_match.group(2))
    if seq <= 0:
        return None
    # Reject any non-positive numeric segment (e.g. "0.85", "1.0-2")
    for seg in re.split(r"[-.]", norm_num):
        if seg.isdigit() and int(seg) <= 0:
            return None
    return chapter, scope_key, seq


def _normalize_term_key(token: str) -> str:
    return re.sub(r"[-_\s]+", "", token).lower()


def _has_technical_signature(token: str) -> bool:
    if "-" in token or "/" in token:
        return True
    if any(ch.isdigit() for ch in token):
        return True
    if len(token) >= 2 and token.isupper():
        return True
    # Internal uppercase letter (e.g., MySQL, FastAPI, gRPC, iOS, eBPF)
    if any(ch.isupper() for ch in token[1:]):
        return True
    return False


def _is_cjk_char(ch: str) -> bool:
    return "\u4e00" <= ch <= "\u9fff"


def _nearest_non_ws_left(text: str, idx: int) -> tuple[int, str] | None:
    pos = idx - 1
    while pos >= 0 and text[pos] in " \t\u00a0":
        pos -= 1
    if pos >= 0:
        return pos, text[pos]
    return None


def _nearest_non_ws_right(text: str, idx: int) -> tuple[int, str] | None:
    pos = idx + 1
    n = len(text)
    while pos < n and text[pos] in " \t\u00a0":
        pos += 1
    if pos < n:
        return pos, text[pos]
    return None


def _extract_sentence_around(text: str, start: int, end: int) -> str:
    s_start = 0
    s_end = len(text)
    for match in _SENTENCE_SPLIT_RE.finditer(text):
        if match.end() <= start:
            s_start = match.end()
        elif match.start() >= end:
            s_end = match.start()
            break
    return text[s_start:s_end]


# ---------------------------------------------------------------------------
# Internal data structures
# ---------------------------------------------------------------------------


@dataclass(slots=True)
class _BlockContext:
    block: DocumentBlock
    order: int
    is_code: bool
    is_toc: bool
    protected: list[tuple[int, int]]
    protected_starts: list[int]
    code_url: list[tuple[int, int]]
    code_url_starts: list[int]
    auto_skip: list[tuple[int, int]]
    auto_skip_starts: list[int]


def _block_is_toc(block: DocumentBlock) -> bool:
    return bool((block.source_meta or {}).get("is_toc"))


def _block_has_visual(block: DocumentBlock) -> bool:
    meta = block.source_meta or {}
    return bool(meta.get("images")) or bool(meta.get("has_drawing"))


def _block_is_caption_style(block: DocumentBlock) -> bool:
    return bool((block.source_meta or {}).get("is_caption_style"))


def _block_is_centered(block: DocumentBlock) -> bool:
    return (block.source_meta or {}).get("alignment") == "center"


def _table_cell_key(block: DocumentBlock) -> tuple[int, int, int] | None:
    """Return ``(table_idx, row_idx, col_idx)`` for a coordinate-bearing ``table_cell`` block."""
    if block.block_type != "table_cell":
        return None
    meta = block.source_meta or {}
    t_idx = meta.get("table_idx")
    r_idx = meta.get("row_idx")
    c_idx = meta.get("col_idx")
    if (
        isinstance(t_idx, int)
        and not isinstance(t_idx, bool)
        and isinstance(r_idx, int)
        and not isinstance(r_idx, bool)
        and isinstance(c_idx, int)
        and not isinstance(c_idx, bool)
    ):
        return (t_idx, r_idx, c_idx)
    return None


def _table_cell_block_sort_key(ctx: _BlockContext) -> tuple[int, int, int]:
    """Order paragraphs within the same physical table cell by ``order_index`` then ``para_idx``."""
    meta = ctx.block.source_meta or {}
    para_idx = meta.get("para_idx")
    p_key = (
        para_idx
        if isinstance(para_idx, int) and not isinstance(para_idx, bool)
        else ctx.order
    )
    return (ctx.block.order_index, p_key, ctx.order)


def _has_partial_protected_overlap(
    start: int,
    end: int,
    ctx: _BlockContext,
) -> bool:
    """Return True if ``[start, end)`` overlaps a protected span without being enclosed by a single one.

    Complete Word ``REF`` cross-reference fields enclose the entire label+number (e.g. ``图 3-9``)
    and must still be checked for ``dangling_reference``.  Boundary-crossing overlaps (e.g. plain
    ``附表`` joined with a ``PAGEREF`` field ``90``) are structural artifacts and must be skipped.
    """
    if not ctx.protected or start >= end:
        return False
    if not _overlaps_merged(start, end, ctx.protected, ctx.protected_starts):
        return False
    return not any(
        ps.start <= start and end <= ps.end
        for ps in ctx.block.protected_spans
        if ps.start < ps.end
    )


@dataclass(slots=True)
class _ParsedHeading:
    scheme: str  # "numeric" | "cn_enum"
    nums: tuple[int, ...]
    raw_prefix: str
    from_auto_prefix: bool
    start: int
    end: int
    heading_level: int


@dataclass(slots=True)
class _TermOccurrence:
    block_id: str
    block_order: int
    start: int
    end: int
    token: str
    in_zh_context: bool
    at_sentence_start: bool
    in_en_heading: bool = False


# ---------------------------------------------------------------------------
# Heading & caption parsing
# ---------------------------------------------------------------------------


def _parse_heading_from_str(
    raw: str,
    *,
    from_auto_prefix: bool,
    heading_level: int,
    text_len: int,
    strict_chapter_boundary: bool = False,
) -> _ParsedHeading | None:
    stripped = raw.lstrip()
    lead = len(raw) - len(stripped)
    if not stripped:
        return None

    ch_re = _CN_CHAPTER_STRICT_RE if strict_chapter_boundary else _CN_CHAPTER_HEADING_RE
    m_cn_ch = ch_re.match(stripped)
    if m_cn_ch:
        num = _parse_chinese_int(m_cn_ch.group(1))
        if num is not None:
            raw_matched = m_cn_ch.group(0).rstrip(" \t:：")
            return _ParsedHeading(
                scheme="numeric",
                nums=(num,),
                raw_prefix=raw_matched,
                from_auto_prefix=from_auto_prefix,
                start=0 if from_auto_prefix else lead,
                end=text_len if from_auto_prefix else lead + len(raw_matched),
                heading_level=1,
            )

    if not strict_chapter_boundary:
        m_cn_sec = _CN_SECTION_HEADING_RE.match(stripped)
        if m_cn_sec:
            num = _parse_chinese_int(m_cn_sec.group(1))
            if num is not None:
                raw_matched = m_cn_sec.group(0).rstrip(" \t:：")
                return _ParsedHeading(
                    scheme="numeric",
                    nums=(num,),
                    raw_prefix=raw_matched,
                    from_auto_prefix=from_auto_prefix,
                    start=0 if from_auto_prefix else lead,
                    end=text_len if from_auto_prefix else lead + len(raw_matched),
                    heading_level=max(2, heading_level),
                )

    m_en_ch = _EN_CHAPTER_RE.match(stripped)
    if m_en_ch:
        num = int(m_en_ch.group(1))
        if num > 0:
            raw_matched = m_en_ch.group(0).rstrip(" \t:：.")
            return _ParsedHeading(
                scheme="numeric",
                nums=(num,),
                raw_prefix=raw_matched,
                from_auto_prefix=from_auto_prefix,
                start=0 if from_auto_prefix else lead,
                end=text_len if from_auto_prefix else lead + len(raw_matched),
                heading_level=1,
            )

    if from_auto_prefix:
        m_auto = _AUTO_DECIMAL_PREFIX_RE.match(stripped)
        if m_auto:
            parts = tuple(int(p) for p in m_auto.group(1).split("."))
            if parts and all(p > 0 for p in parts):
                return _ParsedHeading(
                    scheme="numeric",
                    nums=parts,
                    raw_prefix=m_auto.group(1),
                    from_auto_prefix=True,
                    start=0,
                    end=text_len,
                    heading_level=heading_level,
                )
        m_cn_enum = _CN_ENUM_HEADING_RE.match(stripped)
        if m_cn_enum:
            num = _parse_chinese_int(m_cn_enum.group(1))
            if num is not None:
                return _ParsedHeading(
                    scheme="cn_enum",
                    nums=(num,),
                    raw_prefix=m_cn_enum.group(0),
                    from_auto_prefix=True,
                    start=0,
                    end=text_len,
                    heading_level=heading_level,
                )
        # Bare Chinese numeral in auto_number_prefix (e.g., "一", "二")
        cn_val = _parse_chinese_int(stripped.rstrip("、.．:："))
        if cn_val is not None:
            return _ParsedHeading(
                scheme="cn_enum",
                nums=(cn_val,),
                raw_prefix=stripped,
                from_auto_prefix=True,
                start=0,
                end=text_len,
                heading_level=heading_level,
            )
        return None

    # Manually typed heading numbers in block.text
    m_dotted = _TEXT_DOTTED_HEADING_RE.match(stripped)
    if m_dotted:
        parts = tuple(int(p) for p in m_dotted.group(1).split("."))
        if 2 <= len(parts) <= 6 and all(1 <= p <= 99 for p in parts):
            raw_matched = m_dotted.group(1)
            return _ParsedHeading(
                scheme="numeric",
                nums=parts,
                raw_prefix=raw_matched,
                from_auto_prefix=False,
                start=lead,
                end=lead + len(raw_matched),
                heading_level=heading_level,
            )

    m_single = _TEXT_SINGLE_HEADING_RE.match(stripped)
    if m_single:
        num = int(m_single.group(1))
        if 1 <= num <= 99:
            raw_matched = m_single.group(1)
            return _ParsedHeading(
                scheme="numeric",
                nums=(num,),
                raw_prefix=raw_matched,
                from_auto_prefix=False,
                start=lead,
                end=lead + len(raw_matched),
                heading_level=heading_level,
            )

    m_cn_enum = _CN_ENUM_HEADING_RE.match(stripped)
    if m_cn_enum:
        num = _parse_chinese_int(m_cn_enum.group(1))
        if num is not None:
            raw_matched = m_cn_enum.group(0)
            return _ParsedHeading(
                scheme="cn_enum",
                nums=(num,),
                raw_prefix=raw_matched,
                from_auto_prefix=False,
                start=lead,
                end=lead + len(raw_matched),
                heading_level=heading_level,
            )

    return None


def _try_parse_caption_line(
    line: str,
    base_offset: int,
    *,
    has_caption_context: bool = False,
    is_caption_style: bool = False,
) -> tuple[str, str, str, int, int, bool] | None:
    """Return ``(kind, raw_label, norm_num, abs_start, abs_end, is_continued)`` if ``line`` is a caption."""
    stripped = line.strip()
    if not stripped:
        return None

    m = _ZH_CAPTION_RE.match(line)
    is_english = False
    if m is None:
        m = _EN_CAPTION_RE.match(line)
        is_english = True
    if m is None:
        return None

    raw_label = m.group(1)
    raw_num = m.group(2)
    rest = m.group(3)

    collapsed_len = len(_CAPTION_WS_COLLAPSE_RE.sub(" ", stripped))
    has_explicit_colon = rest.lstrip(" \t\u00a0\u3000").startswith((":", "："))
    has_separator = bool(rest) and rest[0] in " \t\u00a0\u3000:：、.．"
    rest_body = rest.lstrip(" \t\u00a0\u3000:：、.．")

    if not has_explicit_colon:
        max_len = 140 if has_caption_context else 90
        if collapsed_len > max_len:
            return None
        if "。" in stripped:
            return None
        if rest_body:
            if not has_separator and _ZH_CAPTION_ATTACHED_NON_CAPTION_RE.match(rest_body):
                return None
            if not is_caption_style and stripped.endswith((":", "：")):
                return None
            if has_caption_context:
                if not is_caption_style:
                    if _ZH_CAPTION_STRONG_CLAUSE_RE.match(rest_body):
                        return None
                    if _EN_CAPTION_BODY_VERB_RE.match(rest_body):
                        return None
            else:
                if _ZH_CAPTION_BODY_CLAUSE_RE.match(rest_body):
                    return None
                if _EN_CAPTION_BODY_VERB_RE.match(rest_body):
                    return None
    else:
        if collapsed_len > 140:
            return None

    label_lower = raw_label.lower()
    if is_english:
        kind = "table" if label_lower.startswith("table") else "figure"
    elif raw_label.startswith("附表"):
        kind = "appendix_table"
    elif raw_label.startswith("附图"):
        kind = "appendix_figure"
    else:
        kind = "table" if ("表" in raw_label) else "figure"

    norm_num = _normalize_ref_num(raw_num)
    if _split_caption_num(norm_num) is None:
        return None

    is_continued = bool(_CONTINUED_CAPTION_RE.search(rest_body))
    abs_start = base_offset + m.start(1)
    abs_end = base_offset + m.end(1)
    return kind, raw_label, norm_num, abs_start, abs_end, is_continued


def _is_acronym_defined_in_context(text: str, start: int, end: int, acronym: str) -> bool:
    # 1. Full name before parenthesized acronym: e.g. 电池管理系统（BMS） or 电池管理系统（...，简称 BMS）
    before = text[:start]
    after = text[end:]
    open_idx = max(before.rfind("（"), before.rfind("("))
    if open_idx != -1 and (start - open_idx) <= 64:
        between_open_and_acr = before[open_idx + 1 :]
        if "）" not in between_open_and_acr and ")" not in between_open_and_acr:
            # Verify closing parenthesis follows soon after acronym
            close_m = re.match(r'^[\s”"\']{0,4}[）)]', after)
            if close_m:
                pre_paren = before[:open_idx].rstrip()
                cjk_before = re.search(r"[\u4e00-\u9fff]{2,}$", pre_paren)
                en_words_before = re.search(r"[A-Za-z]{2,}(?:\s+[A-Za-z]{2,})+$", pre_paren)
                if cjk_before or en_words_before:
                    return True

    # 2. Acronym followed by parenthesized full name: e.g. MQTT（消息队列遥测传输）
    m_after = _ACRONYM_AFTER_PAREN_RE.match(after)
    if m_after:
        inside = m_after.group(1).strip()
        if not _ACRONYM_NON_DEF_PAREN_RE.match(inside):
            cjk_count = len(_CJK_CHAR_RE.findall(inside))
            en_words = re.findall(r"[A-Za-z]{2,}", inside)
            if cjk_count >= 2 or len(en_words) >= 2:
                return True

    # 3. Explicit definition phrasing in the same sentence
    if _ACRONYM_DEF_AFTER_RE.match(after):
        return True
    if _ACRONYM_DEF_BEFORE_RE.search(before):
        return True

    sentence = _extract_sentence_around(text, start, end)
    if re.search(
        rf"{re.escape(acronym)}[，,\s]{{0,3}}(?:全称|简称|英文全称|中文全称|是指|意为)",
        sentence,
    ):
        return True
    return False


# ---------------------------------------------------------------------------
# Main Checker
# ---------------------------------------------------------------------------


class HardRulesChecker:
    """Layer 2 offline hard-rule & structural consistency engine."""

    def check(
        self,
        blocks: list[DocumentBlock],
        enabled_rules: dict[str, bool] | None = None,
        canonical_terms: set[str] | None = None,
    ) -> list[DraftIssue]:
        if not blocks:
            return []

        effective: dict[str, bool] = {**DEFAULT_ENABLED_RULES, **(enabled_rules or {})}

        contexts: list[_BlockContext] = []
        block_order_map: dict[str, int] = {}
        for idx, block in enumerate(blocks):
            block_order_map[block.block_id] = idx
            text = block.text or ""
            is_code = _is_fenced_code_block(text)
            is_toc = _block_is_toc(block)
            protected = _protected_spans_for_block(block)
            code_url = [] if is_code else _collect_code_url_spans(text)
            auto_skip = _merge_spans(protected + code_url)
            contexts.append(
                _BlockContext(
                    block=block,
                    order=idx,
                    is_code=is_code,
                    is_toc=is_toc,
                    protected=protected,
                    protected_starts=[s[0] for s in protected],
                    code_url=code_url,
                    code_url_starts=[s[0] for s in code_url],
                    auto_skip=auto_skip,
                    auto_skip_starts=[s[0] for s in auto_skip],
                )
            )

        issues: list[DraftIssue] = []

        if effective.get("numbering_and_refs", True):
            issues.extend(self._check_numbering_and_refs(contexts))

        if effective.get("term_consistency", True):
            issues.extend(self._check_term_consistency(contexts, canonical_terms))

        if effective.get("undefined_acronym", False):
            issues.extend(self._check_undefined_acronyms(contexts))

        if effective.get("unit_casing", True):
            issues.extend(self._check_unit_casing(contexts))

        if effective.get("punctuation_and_width", True):
            issues.extend(self._check_punctuation_and_width(contexts))

        issues.sort(
            key=lambda i: (
                block_order_map.get(i.block_id, 0),
                i.start_offset,
                i.end_offset,
                i.rule_code,
            )
        )
        return issues

    # ------------------------------------------------------------------
    # Rule 1: Heading numbering, figure/table captions, cross-references
    # ------------------------------------------------------------------

    def _check_numbering_and_refs(self, contexts: list[_BlockContext]) -> list[DraftIssue]:
        issues: list[DraftIssue] = []

        current_chapter: str | None = None
        seen_headings: set[tuple[Any, ...]] = set()
        last_under_parent: dict[tuple[Any, ...], int] = {}
        active_level_nums: dict[int, int | str] = {}

        defined_captions: set[tuple[str, str]] = set()
        last_caption_seq: dict[tuple[str, str], int] = {}
        caption_def_spans: dict[str, list[tuple[int, int]]] = defaultdict(list)

        # Pre-compute structural caption context signals for each block:
        # explicit caption style, centered alignment, or adjacency to a visual/table block.
        n_ctx = len(contexts)
        caption_context_flags: list[tuple[bool, bool]] = []
        for idx, ctx in enumerate(contexts):
            blk = ctx.block
            is_cap_style = _block_is_caption_style(blk)
            is_centered = _block_is_centered(blk)
            has_adj = False
            if blk.block_type == "paragraph" and not ctx.is_toc and not ctx.is_code:
                if _block_has_visual(blk):
                    has_adj = True
                else:
                    if idx > 0:
                        prev_blk = contexts[idx - 1].block
                        if _block_has_visual(prev_blk) or prev_blk.block_type == "table_cell":
                            has_adj = True
                    if not has_adj and idx + 1 < n_ctx:
                        next_blk = contexts[idx + 1].block
                        if _block_has_visual(next_blk) or next_blk.block_type == "table_cell":
                            has_adj = True
            caption_context_flags.append((is_cap_style or is_centered or has_adj, is_cap_style))

        # Pass 1: Headings & caption definitions in reading order
        for idx, ctx in enumerate(contexts):
            block = ctx.block
            text = block.text or ""
            if ctx.is_code or ctx.is_toc:
                continue

            is_explicit_heading = (
                block.block_type == "heading" or block.heading_level is not None
            )

            # Check appendix / backmatter headings first
            if is_explicit_heading or (
                block.block_type == "paragraph"
                and len(text.strip()) <= 60
                and "。" not in text
            ):
                stripped = text.strip()
                app_re = _APPENDIX_HEADING_RE if is_explicit_heading else _APPENDIX_STRICT_RE
                m_app = app_re.match(stripped)
                if m_app:
                    rest_after_app = stripped[m_app.end() :].strip()
                    is_body_leadin = (not is_explicit_heading) and (
                        stripped.endswith((":", "："))
                        or (
                            bool(rest_after_app)
                            and (
                                _ZH_CAPTION_BODY_CLAUSE_RE.match(rest_after_app) is not None
                                or _EN_CAPTION_BODY_VERB_RE.match(rest_after_app) is not None
                            )
                        )
                    )
                    if not is_body_leadin:
                        app_letter = (m_app.group(1) or m_app.group(2) or "").upper()
                        if app_letter:
                            current_chapter = app_letter
                            active_level_nums.clear()
                            active_level_nums[1] = app_letter
                        continue
                if is_explicit_heading and _BACKMATTER_HEADING_RE.match(stripped):
                    current_chapter = None
                    active_level_nums.clear()
                    continue

            # Heading numbering extraction
            parsed_heading: _ParsedHeading | None = None
            if is_explicit_heading:
                h_level = block.heading_level or 1
                if block.auto_number_prefix and block.auto_number_prefix.strip():
                    parsed_heading = _parse_heading_from_str(
                        block.auto_number_prefix.strip(),
                        from_auto_prefix=True,
                        heading_level=h_level,
                        text_len=len(text),
                    )
                if parsed_heading is None and text.strip():
                    parsed_heading = _parse_heading_from_str(
                        text,
                        from_auto_prefix=False,
                        heading_level=h_level,
                        text_len=len(text),
                    )
            elif (
                block.block_type == "paragraph"
                and len(text.strip()) <= 60
                and "。" not in text
                and (_CN_CHAPTER_STRICT_RE.match(text.strip()) or _EN_CHAPTER_RE.match(text.strip()))
            ):
                parsed_heading = _parse_heading_from_str(
                    text,
                    from_auto_prefix=False,
                    heading_level=1,
                    text_len=len(text),
                    strict_chapter_boundary=True,
                )

            if parsed_heading is not None:
                current_chapter = self._validate_heading(
                    block=block,
                    parsed=parsed_heading,
                    current_chapter=current_chapter,
                    seen_headings=seen_headings,
                    last_under_parent=last_under_parent,
                    active_level_nums=active_level_nums,
                    issues=issues,
                )
                continue

            # Caption definitions (paragraphs & multi-line PDF page blocks)
            if block.block_type in ("paragraph", "pdf_page_block") and text.strip():
                has_cap_ctx, is_cap_style = (
                    caption_context_flags[idx]
                    if block.block_type == "paragraph"
                    else (False, False)
                )
                line_base = 0
                for raw_line in text.splitlines(keepends=True):
                    line_clean = raw_line.rstrip("\r\n")
                    # In PDF page blocks, inline chapter headings also update current_chapter
                    if block.block_type == "pdf_page_block" and len(line_clean.strip()) <= 60:
                        m_pdf_ch = _CN_CHAPTER_STRICT_RE.match(
                            line_clean.strip()
                        ) or _EN_CHAPTER_RE.match(line_clean.strip())
                        if m_pdf_ch:
                            ch_val = _parse_chinese_int(m_pdf_ch.group(1))
                            if ch_val is not None:
                                current_chapter = str(ch_val)
                                line_base += len(raw_line)
                                continue

                    cap = _try_parse_caption_line(
                        line_clean,
                        line_base,
                        has_caption_context=has_cap_ctx,
                        is_caption_style=is_cap_style,
                    )
                    if cap is not None:
                        kind, raw_label, norm_num, cap_start, cap_end, is_continued = cap
                        caption_def_spans[block.block_id].append((cap_start, cap_end))
                        self._validate_caption(
                            block=block,
                            kind=kind,
                            raw_label=raw_label,
                            norm_num=norm_num,
                            cap_start=cap_start,
                            cap_end=cap_end,
                            is_continued=is_continued,
                            current_chapter=current_chapter,
                            defined_captions=defined_captions,
                            last_caption_seq=last_caption_seq,
                            issues=issues,
                        )
                    line_base += len(raw_line)

        # Pass 2: Body cross-reference validation (allows forward references)
        for ctx in contexts:
            block = ctx.block
            text = block.text or ""
            if ctx.is_code or ctx.is_toc or not text.strip():
                continue
            def_spans = _merge_spans(caption_def_spans.get(block.block_id, []))
            def_starts = [s[0] for s in def_spans]
            self._scan_block_references(
                ctx=ctx,
                defined_captions=defined_captions,
                def_spans=def_spans,
                def_starts=def_starts,
                issues=issues,
            )

        return issues

    def _validate_heading(
        self,
        *,
        block: DocumentBlock,
        parsed: _ParsedHeading,
        current_chapter: str | None,
        seen_headings: set[tuple[Any, ...]],
        last_under_parent: dict[tuple[Any, ...], int],
        active_level_nums: dict[int, int | str],
        issues: list[DraftIssue],
    ) -> str | None:
        nums = parsed.nums
        val = nums[-1]

        def _emit_heading_issue(rule_code: str, severity: str, reason: str) -> None:
            orig_text = block.text if parsed.from_auto_prefix else block.text[parsed.start : parsed.end]
            issues.append(
                DraftIssue(
                    block_id=block.block_id,
                    start_offset=parsed.start,
                    end_offset=parsed.end,
                    original_text=orig_text,
                    suggested_text="",
                    category="numbering",
                    severity="error" if severity == "error" else "warning",
                    source="hard_rule",
                    reason=reason,
                    is_paragraph_level=parsed.from_auto_prefix,
                    confidence=0.95,
                    rule_code=rule_code,
                )
            )

        if len(nums) == 1:
            eff_level = parsed.heading_level
            if eff_level == 1:
                parent_key: tuple[Any, ...] = (parsed.scheme, "root")
                full_key: tuple[Any, ...] = (parsed.scheme, "root", val)
                for lvl in list(active_level_nums.keys()):
                    if lvl > 1:
                        del active_level_nums[lvl]
                active_level_nums[1] = val
                new_chapter: str | None = str(val)
            else:
                ancestor_path = tuple(active_level_nums.get(lvl, 0) for lvl in range(1, eff_level))
                parent_key = (parsed.scheme, "lvl", eff_level, ancestor_path)
                full_key = (parsed.scheme, "lvl", eff_level, ancestor_path, val)
                for lvl in list(active_level_nums.keys()):
                    if lvl > eff_level:
                        del active_level_nums[lvl]
                active_level_nums[eff_level] = val
                new_chapter = current_chapter
        else:
            parent_key = ("numeric", "dotted", nums[:-1])
            full_key = ("numeric", "dotted", nums)
            if full_key in seen_headings:
                _emit_heading_issue(
                    "heading_duplicate",
                    "error",
                    f"标题编号重复：编号“{parsed.raw_prefix}”在全文中已出现过",
                )
                return current_chapter
            if (
                current_chapter is not None
                and current_chapter.isdigit()
                and nums[0] != int(current_chapter)
            ):
                _emit_heading_issue(
                    "heading_skip",
                    "warning",
                    f"标题编号“{parsed.raw_prefix}”所属章号与当前第 {current_chapter} 章不连续，请核对章节编号",
                )
                seen_headings.add(full_key)
                last_under_parent[parent_key] = val
                return current_chapter
            new_chapter = current_chapter if current_chapter is not None else str(nums[0])
            for lvl in list(active_level_nums.keys()):
                if lvl > len(nums):
                    del active_level_nums[lvl]
            for lvl_idx, part_val in enumerate(nums, start=1):
                active_level_nums[lvl_idx] = part_val

        if full_key in seen_headings:
            _emit_heading_issue(
                "heading_duplicate",
                "error",
                f"标题编号重复：编号“{parsed.raw_prefix}”在全文中已出现过",
            )
            return new_chapter

        seen_headings.add(full_key)
        prev = last_under_parent.get(parent_key)
        if prev is not None:
            if val > prev + 1:
                expected_label = (
                    ".".join(str(x) for x in (*nums[:-1], prev + 1))
                    if len(nums) >= 2
                    else str(prev + 1)
                )
                _emit_heading_issue(
                    "heading_skip",
                    "warning",
                    f"标题编号跳号：当前为“{parsed.raw_prefix}”，紧接前序编号预期应为“{expected_label}”",
                )
            elif val < prev:
                _emit_heading_issue(
                    "heading_skip",
                    "warning",
                    f"标题编号倒序：当前为“{parsed.raw_prefix}”，小于前序同级编号",
                )
        elif (len(nums) >= 2 or parsed.heading_level >= 2) and val > 1:
            expected_label = (
                ".".join(str(x) for x in (*nums[:-1], 1)) if len(nums) >= 2 else "1"
            )
            _emit_heading_issue(
                "heading_skip",
                "warning",
                f"子标题编号跳号：当前为“{parsed.raw_prefix}”，该层级首个编号预期应为“{expected_label}”",
            )

        last_under_parent[parent_key] = val
        return new_chapter

    def _validate_caption(
        self,
        *,
        block: DocumentBlock,
        kind: str,
        raw_label: str,
        norm_num: str,
        cap_start: int,
        cap_end: int,
        is_continued: bool,
        current_chapter: str | None,
        defined_captions: set[tuple[str, str]],
        last_caption_seq: dict[tuple[str, str], int],
        issues: list[DraftIssue],
    ) -> None:
        split_info = _split_caption_num(norm_num)
        if split_info is None:
            return
        cap_chapter, scope_key, seq = split_info
        cap_key = (kind, norm_num)
        kind_cn = {
            "figure": "图",
            "table": "表",
            "appendix_figure": "附图",
            "appendix_table": "附表",
        }.get(kind, "图表")

        chapter_mismatched = False
        if cap_chapter is not None and current_chapter is not None and cap_chapter != current_chapter:
            chapter_mismatched = True
            chapter_desc = (
                f"附录 {current_chapter}" if current_chapter.isalpha() else f"第 {current_chapter} 章"
            )
            issues.append(
                DraftIssue(
                    block_id=block.block_id,
                    start_offset=cap_start,
                    end_offset=cap_end,
                    original_text=raw_label,
                    suggested_text="",
                    category="numbering",
                    severity="error",
                    source="hard_rule",
                    reason=(
                        f"题注章号与当前章节不符：“{raw_label}”位于{chapter_desc}内，"
                        f"章号前缀应为“{current_chapter}”"
                    ),
                    is_paragraph_level=False,
                    confidence=0.95,
                    rule_code="caption_chapter_mismatch",
                )
            )

        if cap_key in defined_captions:
            if is_continued:
                return
            issues.append(
                DraftIssue(
                    block_id=block.block_id,
                    start_offset=cap_start,
                    end_offset=cap_end,
                    original_text=raw_label,
                    suggested_text="",
                    category="numbering",
                    severity="error",
                    source="hard_rule",
                    reason=f"题注编号重复：“{raw_label}”在全文中已定义过",
                    is_paragraph_level=False,
                    confidence=0.98,
                    rule_code="caption_duplicate",
                )
            )
            return

        defined_captions.add(cap_key)
        if chapter_mismatched:
            return

        seq_scope = (kind, scope_key)
        prev_seq = last_caption_seq.get(seq_scope)
        if prev_seq is not None:
            if seq > prev_seq + 1:
                expected = f"{scope_key}{prev_seq + 1}"
                issues.append(
                    DraftIssue(
                        block_id=block.block_id,
                        start_offset=cap_start,
                        end_offset=cap_end,
                        original_text=raw_label,
                        suggested_text="",
                        category="numbering",
                        severity="warning",
                        source="hard_rule",
                        reason=(
                            f"{kind_cn}题注编号跳号：当前为“{raw_label}”，"
                            f"预期应为“{kind_cn} {expected}”"
                        ),
                        is_paragraph_level=False,
                        confidence=0.92,
                        rule_code="caption_skip",
                    )
                )
        elif seq > 1:
            expected = f"{scope_key}1"
            issues.append(
                DraftIssue(
                    block_id=block.block_id,
                    start_offset=cap_start,
                    end_offset=cap_end,
                    original_text=raw_label,
                    suggested_text="",
                    category="numbering",
                    severity="warning",
                    source="hard_rule",
                    reason=(
                        f"{kind_cn}题注起始编号跳号：当前为“{raw_label}”，"
                        f"首个编号预期应为“{kind_cn} {expected}”"
                    ),
                    is_paragraph_level=False,
                    confidence=0.90,
                    rule_code="caption_skip",
                )
            )

        last_caption_seq[seq_scope] = seq

    def _scan_block_references(
        self,
        *,
        ctx: _BlockContext,
        defined_captions: set[tuple[str, str]],
        def_spans: list[tuple[int, int]],
        def_starts: list[int],
        issues: list[DraftIssue],
    ) -> None:
        text = ctx.block.text
        reported_spans: list[tuple[int, int]] = []

        def _is_valid_ref_num(norm_num: str, match_end: int, *, is_chained: bool = False) -> bool:
            if _split_caption_num(norm_num) is None:
                return False
            if norm_num.isdigit():
                val = int(norm_num)
                if val <= 0 or 1900 <= val <= 2100:
                    return False
                if match_end < len(text) and _REF_NUM_TRAILING_UNIT_RE.match(text[match_end:]):
                    return False
            if is_chained and match_end < len(text):
                tail = text[match_end:]
                if _CHAINED_TRAILING_UNIT_RE.match(tail) or _CHAINED_TRAILING_EN_UNIT_RE.match(tail):
                    return False
            return True

        def _check_and_emit(kind: str, norm_num: str, start: int, end: int) -> None:
            if (kind, norm_num) in defined_captions:
                return
            if any(start < r_end and r_start < end for r_start, r_end in reported_spans):
                return
            reported_spans.append((start, end))
            kind_cn = {
                "figure": "图",
                "table": "表",
                "appendix_figure": "附图",
                "appendix_table": "附表",
            }.get(kind, "图表")
            raw_ref = text[start:end]
            issues.append(
                DraftIssue(
                    block_id=ctx.block.block_id,
                    start_offset=start,
                    end_offset=end,
                    original_text=raw_ref,
                    suggested_text="",
                    category="cross_ref",
                    severity="error",
                    source="hard_rule",
                    reason=f"悬空交叉引用：正文引用了“{raw_ref}”，但全文未找到对应的{kind_cn} {norm_num} 题注",
                    is_paragraph_level=False,
                    confidence=0.95,
                    rule_code="dangling_reference",
                )
            )

        def _scan_chained(kind: str, prev_norm: str, pos: int) -> None:
            prev_sep = "-" if "-" in prev_norm else ("." if "." in prev_norm else None)
            while pos < len(text):
                cm = _CHAINED_REF_RE.match(text, pos)
                if cm is None:
                    break
                c_start, c_end = cm.span("num")
                if (
                    _overlaps_merged(c_start, c_end, def_spans, def_starts)
                    or _overlaps_merged(c_start, c_end, ctx.code_url, ctx.code_url_starts)
                    or _has_partial_protected_overlap(c_start, c_end, ctx)
                ):
                    break
                c_norm = _normalize_ref_num(cm.group("num"))
                sep_char = cm.group("sep")
                if sep_char == "," and prev_sep is not None and prev_sep not in c_norm:
                    break
                if not _is_valid_ref_num(c_norm, c_end, is_chained=True):
                    break
                _check_and_emit(kind, c_norm, c_start, c_end)
                pos = c_end

        # Chinese figure/table references
        for m in _ZH_REF_RE.finditer(text):
            start, end = m.span()
            if (
                _overlaps_merged(start, end, def_spans, def_starts)
                or _overlaps_merged(start, end, ctx.code_url, ctx.code_url_starts)
                or _has_partial_protected_overlap(m.start("label"), m.end("num"), ctx)
            ):
                continue
            prefix = m.group("prefix") or ""
            label = m.group("label")
            norm_num = _normalize_ref_num(m.group("num"))
            if label == "附表":
                kind = "appendix_table"
            elif label == "附图":
                kind = "appendix_figure"
            else:
                kind = "table" if "表" in label else "figure"

            if not prefix and not label.startswith("附"):
                prev_ch = text[start - 1] if start > 0 else ""
                if norm_num.isdigit():
                    compound_prev = (
                        _ZH_TABLE_COMPOUND_PREV if kind == "table" else _ZH_FIGURE_COMPOUND_PREV
                    )
                    if prev_ch in compound_prev:
                        continue
                elif kind == "table" and prev_ch == "图":
                    # Avoid matching "表 1-1" inside "图表 1-1"
                    continue

            if not _is_valid_ref_num(norm_num, end):
                continue

            _check_and_emit(kind, norm_num, start, end)
            _scan_chained(kind, norm_num, end)

        # English Figure/Fig./Table references
        for m in _EN_REF_RE.finditer(text):
            start, end = m.span()
            if (
                _overlaps_merged(start, end, def_spans, def_starts)
                or _overlaps_merged(start, end, ctx.code_url, ctx.code_url_starts)
                or _has_partial_protected_overlap(m.start("label"), m.end("num"), ctx)
            ):
                continue
            label_lower = m.group("label").lower()
            kind = "table" if label_lower.startswith("table") else "figure"
            norm_num = _normalize_ref_num(m.group("num"))
            if not _is_valid_ref_num(norm_num, end):
                continue

            _check_and_emit(kind, norm_num, start, end)
            _scan_chained(kind, norm_num, end)

    # ------------------------------------------------------------------
    # Rule 2: Document-wide term/acronym casing & hyphenation consistency
    # ------------------------------------------------------------------

    def _check_term_consistency(
        self,
        contexts: list[_BlockContext],
        canonical_terms: set[str] | None,
    ) -> list[DraftIssue]:
        canonical_by_key: dict[str, str] = {}
        special_canonical_patterns: list[tuple[str, str, re.Pattern[str]]] = []
        if canonical_terms:
            ranked_canonicals = sorted(
                (t.strip() for t in canonical_terms if t and t.strip()),
                key=lambda v: (
                    -(1 if not v.islower() else 0),
                    -(1 if "-" in v else 0),
                    -(1 if (any(c.isupper() for c in v[1:]) and any(c.islower() for c in v)) else 0),
                    v,
                ),
            )
            for cleaned in ranked_canonicals:
                if not any(ch.isascii() and ch.isalpha() for ch in cleaned):
                    continue
                key = _normalize_term_key(cleaned)
                canonical_by_key.setdefault(key, cleaned)
                if any(ch in cleaned for ch in ".+#"):
                    pat = re.compile(
                        rf"(?<![A-Za-z0-9_]){re.escape(cleaned)}(?![A-Za-z0-9_])",
                        re.IGNORECASE,
                    )
                    special_canonical_patterns.append((key, cleaned, pat))

        grouped: dict[str, list[_TermOccurrence]] = defaultdict(list)

        for ctx in contexts:
            if ctx.is_code or ctx.is_toc:
                continue
            text = ctx.block.text or ""
            if not text:
                continue
            in_zh = bool(_HAS_CJK_RE.search(text))
            in_en_heading = (not in_zh) and (
                ctx.block.block_type == "heading" or ctx.block.heading_level is not None
            )
            seen_special_spans: list[tuple[int, int]] = []

            # Match special-char canonical terms (e.g. Node.js, C++, C#)
            for key, _canon, pat in special_canonical_patterns:
                for m in pat.finditer(text):
                    s, e = m.span()
                    if _overlaps_merged(s, e, ctx.auto_skip, ctx.auto_skip_starts):
                        continue
                    seen_special_spans.append((s, e))
                    left = _nearest_non_ws_left(text, s)
                    at_start = left is None or left[1] in ".!?\n。！？：:；;"
                    grouped[key].append(
                        _TermOccurrence(
                            block_id=ctx.block.block_id,
                            block_order=ctx.order,
                            start=s,
                            end=e,
                            token=m.group(0),
                            in_zh_context=in_zh,
                            at_sentence_start=at_start,
                            in_en_heading=in_en_heading,
                        )
                    )

            seen_special_merged = _merge_spans(seen_special_spans)
            seen_special_starts = [s[0] for s in seen_special_merged]

            for m in _TERM_TOKEN_RE.finditer(text):
                token = m.group(1)
                s, e = m.span(1)
                if _overlaps_merged(s, e, ctx.auto_skip, ctx.auto_skip_starts):
                    continue
                if _overlaps_merged(s, e, seen_special_merged, seen_special_starts):
                    continue

                # Skip engineering/SI units immediately preceded by a number
                if token in _ALL_KNOWN_UNIT_TOKENS and _PRECEDED_BY_NUMBER_RE.search(text[:s]):
                    continue

                # Skip structural labels followed by numbers (Figure 1, Table 2, Section 3)
                if token.lower() in _STRUCTURAL_EN_WORDS and _FOLLOWED_BY_NUMBER_RE.match(text[e:]):
                    continue

                norm_key = _normalize_term_key(token)
                if len(norm_key) < 2 and norm_key not in canonical_by_key:
                    continue

                left = _nearest_non_ws_left(text, s)
                at_start = left is None or left[1] in ".!?\n。！？：:；;"
                grouped[norm_key].append(
                    _TermOccurrence(
                        block_id=ctx.block.block_id,
                        block_order=ctx.order,
                        start=s,
                        end=e,
                        token=token,
                        in_zh_context=in_zh,
                        at_sentence_start=at_start,
                        in_en_heading=in_en_heading,
                    )
                )

        issues: list[DraftIssue] = []
        for norm_key, occs in grouped.items():
            counts = Counter(o.token for o in occs)
            if len(counts) < 2:
                continue

            in_canonical = norm_key in canonical_by_key
            has_tech_sig = any(_has_technical_signature(v) for v in counts)

            if not in_canonical and not has_tech_sig:
                if norm_key in _EN_STOPWORDS:
                    continue
                # Guard against normal English sentence-initial / heading Title Case vs lowercase
                non_lower_occs = [o for o in occs if not o.token.islower()]
                if all(
                    (not o.in_zh_context) and (o.at_sentence_start or o.in_en_heading)
                    for o in non_lower_occs
                ):
                    continue

            first_seen: dict[str, int] = {}
            for pos, occ in enumerate(occs):
                first_seen.setdefault(occ.token, pos)

            if in_canonical:
                winner = canonical_by_key[norm_key]
                from_canonical = True
            else:
                winner = max(
                    counts.keys(),
                    key=lambda v: (
                        counts[v],
                        1 if not v.islower() else 0,
                        1 if "-" in v else 0,
                        1 if (any(c.isupper() for c in v[1:]) and any(c.islower() for c in v)) else 0,
                        -first_seen[v],
                    ),
                )
                from_canonical = False

            basis = "标准术语" if from_canonical else "全文高频写法"
            confidence = 0.90 if from_canonical else 0.85

            for occ in occs:
                if occ.token == winner:
                    continue
                issues.append(
                    DraftIssue(
                        block_id=occ.block_id,
                        start_offset=occ.start,
                        end_offset=occ.end,
                        original_text=occ.token,
                        suggested_text=winner,
                        category="term_consistency",
                        severity="warning",
                        source="hard_rule",
                        reason=(
                            f"全篇术语写法不一致：“{occ.token}”与{basis}“{winner}”不统一，"
                            f"建议统一为“{winner}”"
                        ),
                        is_paragraph_level=False,
                        confidence=confidence,
                        rule_code="term_consistency",
                    )
                )

        return issues

    # ------------------------------------------------------------------
    # Rule 3: Optional first-occurrence undefined English acronym check
    # ------------------------------------------------------------------

    def _check_undefined_acronyms(self, contexts: list[_BlockContext]) -> list[DraftIssue]:
        issues: list[DraftIssue] = []
        defined: set[str] = set()
        flagged: set[str] = set()
        in_glossary_section = False

        for ctx in contexts:
            block = ctx.block
            text = block.text or ""
            if ctx.is_code or ctx.is_toc or not text:
                continue

            if block.block_type == "heading" or block.heading_level is not None:
                in_glossary_section = bool(_GLOSSARY_HEADING_RE.search(text))

            for m in _ACRONYM_RE.finditer(text):
                acronym = m.group(1)
                s, e = m.span(1)
                if _overlaps_merged(s, e, ctx.auto_skip, ctx.auto_skip_starts):
                    continue
                if acronym in _ROMAN_NUMERALS:
                    continue
                if acronym in _ALL_KNOWN_UNIT_TOKENS and _PRECEDED_BY_NUMBER_RE.search(text[:s]):
                    continue
                if acronym in _STANDARD_CODE_PREFIXES and _STANDARD_CODE_SUFFIX_RE.match(text[e:]):
                    continue
                if acronym in defined or acronym in flagged:
                    continue

                if in_glossary_section or _is_acronym_defined_in_context(text, s, e, acronym):
                    defined.add(acronym)
                    continue

                flagged.add(acronym)
                issues.append(
                    DraftIssue(
                        block_id=block.block_id,
                        start_offset=s,
                        end_offset=e,
                        original_text=acronym,
                        suggested_text="",
                        category="term_consistency",
                        severity="info",
                        source="hard_rule",
                        reason=(
                            f"英文缩写“{acronym}”首次出现时未检测到中文全称或释义说明，"
                            f"建议补充首次定义"
                        ),
                        is_paragraph_level=False,
                        confidence=0.75,
                        rule_code="undefined_acronym",
                    )
                )

        return issues

    # ------------------------------------------------------------------
    # Rule 4: Engineering / SI unit casing
    # ------------------------------------------------------------------

    def _check_unit_casing(self, contexts: list[_BlockContext]) -> list[DraftIssue]:
        issues: list[DraftIssue] = []

        for ctx in contexts:
            if ctx.is_code or ctx.is_toc:
                continue
            text = ctx.block.text or ""
            if not text:
                continue
            seen_spans: set[tuple[int, int]] = set()

            for m in _UNIT_AFTER_NUMBER_RE.finditer(text):
                raw_unit = m.group(1)
                u_start, u_end = m.span(1)
                if _overlaps_merged(u_start, u_end, ctx.auto_skip, ctx.auto_skip_starts):
                    continue
                canonical = BUILTIN_UNIT_RULES.get(raw_unit)
                if canonical is None or canonical == raw_unit:
                    continue
                # Avoid converting bit-rate expressions like "100 kb/s" into "100 KB/s"
                if raw_unit in _BITRATE_SLASH_UNITS and text[u_end:].startswith(
                    ("/s", "/S", "/sec")
                ):
                    continue

                seen_spans.add((u_start, u_end))
                issues.append(
                    DraftIssue(
                        block_id=ctx.block.block_id,
                        start_offset=u_start,
                        end_offset=u_end,
                        original_text=raw_unit,
                        suggested_text=canonical,
                        category="unit",
                        severity="warning",
                        source="hard_rule",
                        reason=f"工程单位大小写不规范：“{raw_unit}”应规范写作“{canonical}”",
                        is_paragraph_level=False,
                        confidence=0.95,
                        rule_code="unit_casing",
                    )
                )

            # Prefix pH notation (e.g., "PH值", "PH=7.0", "ph 7.2")
            for m in _PH_PREFIX_RE.finditer(text):
                raw_unit = m.group(1)
                u_start, u_end = m.span(1)
                if (u_start, u_end) in seen_spans:
                    continue
                if _overlaps_merged(u_start, u_end, ctx.auto_skip, ctx.auto_skip_starts):
                    continue
                issues.append(
                    DraftIssue(
                        block_id=ctx.block.block_id,
                        start_offset=u_start,
                        end_offset=u_end,
                        original_text=raw_unit,
                        suggested_text="pH",
                        category="unit",
                        severity="warning",
                        source="hard_rule",
                        reason=f"化学/工程符号大小写不规范：“{raw_unit}”应规范写作“pH”",
                        is_paragraph_level=False,
                        confidence=0.95,
                        rule_code="unit_casing",
                    )
                )

            # Miscased Celsius unit tokens (e.g., "25°c", "25 oC" -> "℃")
            for m in _TEMP_UNIT_MISCASED_RE.finditer(text):
                raw_unit = m.group(1)
                u_start, u_end = m.span(1)
                if (u_start, u_end) in seen_spans:
                    continue
                if _overlaps_merged(u_start, u_end, ctx.auto_skip, ctx.auto_skip_starts):
                    continue
                issues.append(
                    DraftIssue(
                        block_id=ctx.block.block_id,
                        start_offset=u_start,
                        end_offset=u_end,
                        original_text=raw_unit,
                        suggested_text="℃",
                        category="unit",
                        severity="warning",
                        source="hard_rule",
                        reason=f"温度单位写法不规范：“{raw_unit}”应规范写作“℃”",
                        is_paragraph_level=False,
                        confidence=0.95,
                        rule_code="unit_casing",
                    )
                )

        return issues

    # ------------------------------------------------------------------
    # Rule 5: Chinese-context ASCII punctuation, brackets, fullwidth digits
    # ------------------------------------------------------------------

    def _check_punctuation_and_width(self, contexts: list[_BlockContext]) -> list[DraftIssue]:
        issues: list[DraftIssue] = []
        cell_groups: dict[tuple[int, int, int], list[_BlockContext]] = {}

        for ctx in contexts:
            if ctx.is_code or ctx.is_toc:
                continue
            text = ctx.block.text or ""
            if not text:
                continue

            punct_numeric = _collect_punct_numeric_spans(text)
            punct_skip = _merge_spans(ctx.auto_skip + punct_numeric)
            punct_skip_starts = [s[0] for s in punct_skip]

            if _HAS_CJK_RE.search(text):
                self._check_ascii_punct_in_zh(
                    block_id=ctx.block.block_id,
                    text=text,
                    skip_spans=punct_skip,
                    skip_starts=punct_skip_starts,
                    issues=issues,
                )

            cell_key = _table_cell_key(ctx.block)
            if cell_key is not None:
                cell_groups.setdefault(cell_key, []).append(ctx)
            else:
                self._check_unclosed_brackets_group([ctx], issues)

            self._check_fullwidth_digits(
                block_id=ctx.block.block_id,
                text=text,
                skip_spans=ctx.auto_skip,
                skip_starts=ctx.auto_skip_starts,
                issues=issues,
            )

        for group in cell_groups.values():
            group.sort(key=_table_cell_block_sort_key)
            self._check_unclosed_brackets_group(group, issues)

        return issues

    def _check_ascii_punct_in_zh(
        self,
        *,
        block_id: str,
        text: str,
        skip_spans: list[tuple[int, int]],
        skip_starts: list[int],
        issues: list[DraftIssue],
    ) -> None:
        # 1. Analyze balanced ASCII parentheses pairs
        paren_stack: list[int] = []
        flagged_paren_indices: set[int] = set()
        for idx, ch in enumerate(text):
            if _overlaps_merged(idx, idx + 1, skip_spans, skip_starts):
                continue
            if ch == "(":
                paren_stack.append(idx)
            elif ch == ")" and paren_stack:
                open_idx = paren_stack.pop()
                inside = text[open_idx + 1 : idx]
                has_cjk_inside = bool(_HAS_CJK_RE.search(inside))
                # Skip math/code calls like O(n), f(x) when inside is pure ASCII
                if (
                    not has_cjk_inside
                    and open_idx > 0
                    and (text[open_idx - 1].isascii() and (text[open_idx - 1].isalnum() or text[open_idx - 1] == "_"))
                ):
                    continue
                # Skip short list markers like (1), (a), (ii)
                if _SHORT_ASCII_MARKER_RE.match(inside):
                    continue
                left = _nearest_non_ws_left(text, open_idx)
                right = _nearest_non_ws_right(text, idx)
                left_is_zh = left is not None and _is_cjk_char(left[1])
                right_is_zh_or_end = right is None or _is_cjk_char(right[1]) or right[1] in _ZH_CONTEXT_PUNCT
                if has_cjk_inside or (left_is_zh and right_is_zh_or_end):
                    flagged_paren_indices.add(open_idx)
                    flagged_paren_indices.add(idx)

        for p_idx in sorted(flagged_paren_indices):
            ch = text[p_idx]
            zh_ch = _ASCII_TO_ZH_PUNCT[ch]
            issues.append(
                DraftIssue(
                    block_id=block_id,
                    start_offset=p_idx,
                    end_offset=p_idx + 1,
                    original_text=ch,
                    suggested_text=zh_ch,
                    category="punctuation",
                    severity="warning",
                    source="hard_rule",
                    reason=f"中文语境下误用英文半角括号“{ch}”，建议改为全角“{zh_ch}”",
                    is_paragraph_level=False,
                    confidence=0.90,
                    rule_code="ascii_punct_in_zh",
                )
            )

        # 2. Check , ; : ? ! in Chinese context
        n = len(text)
        for idx, ch in enumerate(text):
            if ch not in {",", ";", ":", "?", "!"}:
                continue
            if _overlaps_merged(idx, idx + 1, skip_spans, skip_starts):
                continue

            # Skip common multi-character ASCII operators (::, !=, :=, ?:)
            prev_raw = text[idx - 1] if idx > 0 else ""
            next_raw = text[idx + 1] if idx + 1 < n else ""
            if ch == ":" and (prev_raw == ":" or next_raw in {":", "=", "/"}):
                continue
            if ch == "!" and next_raw == "=":
                continue
            if ch == "?" and next_raw == ":":
                continue

            left = _nearest_non_ws_left(text, idx)
            right = _nearest_non_ws_right(text, idx)
            left_is_zh = left is not None and (_is_cjk_char(left[1]) or left[1] in _ZH_CLOSING_PUNCT)
            right_is_zh = right is not None and _is_cjk_char(right[1])

            if left_is_zh or right_is_zh:
                zh_ch = _ASCII_TO_ZH_PUNCT[ch]
                issues.append(
                    DraftIssue(
                        block_id=block_id,
                        start_offset=idx,
                        end_offset=idx + 1,
                        original_text=ch,
                        suggested_text=zh_ch,
                        category="punctuation",
                        severity="warning",
                        source="hard_rule",
                        reason=f"中文语境下误用英文半角标点“{ch}”，建议改为中文全角标点“{zh_ch}”",
                        is_paragraph_level=False,
                        confidence=0.92,
                        rule_code="ascii_punct_in_zh",
                    )
                )

    def _check_unclosed_brackets_group(
        self,
        group: list[_BlockContext],
        issues: list[DraftIssue],
    ) -> None:
        stack: list[tuple[str, str, int]] = []
        straight_quote_positions: list[tuple[str, int]] = []

        for ctx in group:
            if ctx.is_code or ctx.is_toc:
                continue
            text = ctx.block.text or ""
            if not text:
                continue
            block_id = ctx.block.block_id
            skip_spans = ctx.auto_skip
            skip_starts = ctx.auto_skip_starts

            for local_idx, ch in enumerate(text):
                if _overlaps_merged(local_idx, local_idx + 1, skip_spans, skip_starts):
                    continue

                if ch == '"':
                    # Ignore inch notation like 19" or 5.5" only when no straight quote is currently open
                    if (
                        len(straight_quote_positions) % 2 == 0
                        and local_idx > 0
                        and text[local_idx - 1].isdigit()
                    ):
                        continue
                    straight_quote_positions.append((block_id, local_idx))
                    continue

                if ch == "’":
                    prev_is_ascii_alpha = (
                        local_idx > 0
                        and text[local_idx - 1].isascii()
                        and text[local_idx - 1].isalpha()
                    )
                    prev_is_ascii_alnum = (
                        local_idx > 0
                        and text[local_idx - 1].isascii()
                        and text[local_idx - 1].isalnum()
                    )
                    next_is_ascii_alpha = (
                        local_idx + 1 < len(text)
                        and text[local_idx + 1].isascii()
                        and text[local_idx + 1].isalpha()
                    )
                    has_open_single_quote = any(item[0] == "‘" for item in stack)
                    # Ignore Word smart apostrophes in English contractions/possessives
                    # (e.g. don’t, Shannon’s, RS-485’s, even inside ‘...’, or users’ when no ‘ is open).
                    if (prev_is_ascii_alnum and next_is_ascii_alpha) or (
                        prev_is_ascii_alpha and not has_open_single_quote
                    ):
                        continue

                if ch in _BRACKET_PAIRS:
                    stack.append((ch, block_id, local_idx))
                elif ch in _CLOSER_TO_OPENER:
                    expected_open = _CLOSER_TO_OPENER[ch]
                    if stack and stack[-1][0] == expected_open:
                        stack.pop()
                        continue

                    # Check for cross-width mismatch on top of stack (e.g., "（...)" or "(...）")
                    if stack and _CROSS_WIDTH_PARTNERS.get(stack[-1][0]) == ch:
                        open_ch, _open_block_id, _open_idx = stack.pop()
                        issues.append(
                            DraftIssue(
                                block_id=block_id,
                                start_offset=local_idx,
                                end_offset=local_idx + 1,
                                original_text=ch,
                                suggested_text="",
                                category="punctuation",
                                severity="warning",
                                source="hard_rule",
                                reason=f"括号全半角不匹配：左括号“{open_ch}”与右括号“{ch}”不成对",
                                is_paragraph_level=False,
                                confidence=0.92,
                                rule_code="unclosed_bracket",
                            )
                        )
                        continue

                    # Search deeper in stack for matching opener
                    match_pos: int | None = None
                    for pos in range(len(stack) - 1, -1, -1):
                        if stack[pos][0] == expected_open:
                            match_pos = pos
                            break

                    if match_pos is not None:
                        # Report intervening unclosed openers above match_pos
                        while len(stack) - 1 > match_pos:
                            u_ch, u_block_id, u_idx = stack.pop()
                            issues.append(
                                DraftIssue(
                                    block_id=u_block_id,
                                    start_offset=u_idx,
                                    end_offset=u_idx + 1,
                                    original_text=u_ch,
                                    suggested_text="",
                                    category="punctuation",
                                    severity="warning",
                                    source="hard_rule",
                                    reason=f"成对符号未闭合：“{u_ch}”缺少对应的“{_BRACKET_PAIRS[u_ch]}”",
                                    is_paragraph_level=False,
                                    confidence=0.90,
                                    rule_code="unclosed_bracket",
                                )
                            )
                        stack.pop()
                        continue

                    # Allow common numbered/lettered list markers like "1)" or "a)" or "1）"
                    if ch in {")", "）"} and _LIST_CLOSER_PREFIX_RE.search(text[:local_idx]):
                        continue

                    issues.append(
                        DraftIssue(
                            block_id=block_id,
                            start_offset=local_idx,
                            end_offset=local_idx + 1,
                            original_text=ch,
                            suggested_text="",
                            category="punctuation",
                            severity="warning",
                            source="hard_rule",
                            reason=f"多余或未匹配的闭合符号：“{ch}”缺少对应的“{expected_open}”",
                            is_paragraph_level=False,
                            confidence=0.90,
                            rule_code="unclosed_bracket",
                        )
                    )

        for open_ch, open_block_id, open_idx in stack:
            issues.append(
                DraftIssue(
                    block_id=open_block_id,
                    start_offset=open_idx,
                    end_offset=open_idx + 1,
                    original_text=open_ch,
                    suggested_text="",
                    category="punctuation",
                    severity="warning",
                    source="hard_rule",
                    reason=f"成对符号未闭合：“{open_ch}”缺少对应的“{_BRACKET_PAIRS[open_ch]}”",
                    is_paragraph_level=False,
                    confidence=0.90,
                    rule_code="unclosed_bracket",
                )
            )

        if len(straight_quote_positions) % 2 == 1:
            q_block_id, q_idx = straight_quote_positions[-1]
            issues.append(
                DraftIssue(
                    block_id=q_block_id,
                    start_offset=q_idx,
                    end_offset=q_idx + 1,
                    original_text='"',
                    suggested_text="",
                    category="punctuation",
                    severity="warning",
                    source="hard_rule",
                    reason='引号未闭合：段落中双引号 " 成对数量不匹配',
                    is_paragraph_level=False,
                    confidence=0.88,
                    rule_code="unclosed_bracket",
                )
            )

    def _check_fullwidth_digits(
        self,
        *,
        block_id: str,
        text: str,
        skip_spans: list[tuple[int, int]],
        skip_starts: list[int],
        issues: list[DraftIssue],
    ) -> None:
        for m in _FULLWIDTH_DIGITS_RE.finditer(text):
            start, end = m.span()
            if _overlaps_merged(start, end, skip_spans, skip_starts):
                continue
            raw = m.group(0)
            halfwidth = "".join(
                "." if ch == "．" else chr(ord(ch) - 0xFEE0) for ch in raw
            )
            issues.append(
                DraftIssue(
                    block_id=block_id,
                    start_offset=start,
                    end_offset=end,
                    original_text=raw,
                    suggested_text=halfwidth,
                    category="punctuation",
                    severity="warning",
                    source="hard_rule",
                    reason=f"检测到全角数字“{raw}”，技术报告中数字应统一使用半角数字“{halfwidth}”",
                    is_paragraph_level=False,
                    confidence=0.98,
                    rule_code="fullwidth_digits",
                )
            )
