from __future__ import annotations

import logging
import math
import re
from collections import Counter, defaultdict
from dataclasses import dataclass
from functools import lru_cache

import ahocorasick
import jieba
from pypinyin import Style, lazy_pinyin

# Silence jieba's default INFO banner so CLI/test stderr stays clean.
jieba.setLogLevel(logging.ERROR)

_CJK_RE = re.compile(r"[\u4e00-\u9fff]")
_CJK_SPAN_RE = re.compile(r"[\u4e00-\u9fff]+")
_URL_RE = re.compile(r"https?://[^\s\u4e00-\u9fff]+", re.IGNORECASE)
_EMAIL_RE = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
_VERSION_RE = re.compile(r"^[vV]\d+(?:\.\d+)+$")
_WHITESPACE_RE = re.compile(r"\s+")
_SENTENCE_SPLIT_RE = re.compile(r"(?:[。！？；!?;\n]+|(?<!\d)\.(?!\d))")


@lru_cache(maxsize=1)
def _get_tech_alnum_re() -> re.Pattern[str]:
    """Lazily compile the technical alnum/standard regex to avoid circular imports with app.engine.

    Branch 1: Technical standards (GB/T 28181-2022, GBZ 331-2024, WS/T 754-2020, ISO 9001, etc.)
    Branch 2: Hyphenated/slashed/dotted-numeric tech models & protocols (RS-485, TCP/IP, Wi-Fi,
              HTTP/1.1), cellular generations (5G), acronyms (API, PLC), CamelCase (PostgreSQL),
              and standalone English technical terms (Kubernetes).
    """
    from app.engine.standard_prefixes import STANDARD_CODE_PREFIX_REGEX_ALT

    return re.compile(
        r"(?<![A-Za-z0-9])"
        rf"(?:{STANDARD_CODE_PREFIX_REGEX_ALT})"
        r"\s*[0-9]+(?:[.\-/][A-Za-z0-9]+)*"
        r"(?![A-Za-z0-9])"
        r"|"
        r"(?<![A-Za-z0-9.])"
        r"(?:"
        r"[A-Za-z][A-Za-z0-9]*(?:[-/][A-Za-z0-9]+|\.[0-9]+)+"
        r"|[3456]G"
        r"|[A-Z][A-Z0-9]{1,15}"
        r"|[A-Z][a-z]+[A-Z][A-Za-z0-9]*"
        r"|[A-Za-z]{3,24}"
        r")"
        r"(?![A-Za-z0-9]|\.[A-Za-z])"
    )

_EN_STOPWORDS: frozenset[str] = frozenset(
    {
        "the", "and", "for", "with", "from", "this", "that", "these", "those",
        "are", "was", "were", "been", "being", "not", "all", "any", "can",
        "has", "have", "had", "will", "would", "should", "could", "may", "might",
        "into", "onto", "over", "under", "about", "above", "below", "between",
        "through", "during", "before", "after", "each", "other", "such", "only",
        "same", "than", "then", "when", "where", "which", "while", "also", "both",
        "but", "its", "our", "out", "per", "see", "set", "use", "used", "using",
        "via", "fig", "table", "section", "page", "etc", "note", "true", "false",
        "null", "none", "http", "https", "www", "com", "org", "net", "cn",
    }
)

_SI_UNIT_STOPWORDS: frozenset[str] = frozenset(
    {
        "hz", "khz", "mhz", "ghz",
        "pa", "kpa", "mpa", "gpa",
        "kw", "mw", "gw",
        "ms", "us", "ns", "min", "sec",
        "bps", "kbps", "mbps", "gbps",
        "kb", "mb", "gb", "tb", "kib", "mib", "gib",
        "ma", "ka", "mv", "kv", "db", "dbm", "rpm", "ppm",
        "mm", "cm", "km", "um", "nm", "kg", "mg",
    }
)

_ZH_STOPWORDS: frozenset[str] = frozenset(
    {
        "通过", "进行", "实现", "支持", "满足", "要求", "采用", "使用", "全部",
        "可以", "需要", "应该", "应当", "必须", "已经", "目前", "当前", "现在",
        "如果", "但是", "因此", "以及", "或者", "由于", "因为", "所以", "虽然",
        "而且", "并且", "同时", "此外", "另外", "关于", "针对", "根据", "按照",
        "依据", "基于", "结合", "配合", "经过", "利用", "借助", "为了", "以便",
        "从而", "进而", "然后", "最后", "首先", "其次", "以下", "以上", "如下",
        "所示", "如图", "如表", "见图", "见表", "本文", "本节", "本章", "上述",
        "所述", "相关", "对应", "相应", "分别", "具体", "详细", "一般", "通常",
        "主要", "基本", "完全", "充分", "有效", "直接", "其中", "包括", "包含",
        "具有", "存在", "出现", "发生", "产生", "形成", "造成", "导致", "提供",
        "保证", "确保", "保障", "遵循", "覆盖", "配备", "提高", "提升", "降低",
        "减少", "增加", "完成", "开展", "作为", "成为", "属于", "对于", "一个",
        "一种", "一些", "部分", "各个", "每个", "所有", "任何", "其他", "其它",
        "没有", "不是", "不会", "不能", "无法", "不同", "相同", "一致", "之间",
        "之中", "之内", "之外", "之后", "之前", "情况", "方面", "问题", "方式",
        "方法", "结果", "效果", "内容", "正常", "稳定", "运行", "详情", "参见",
        "联系", "读取", "更新", "仍然", "还是", "实测",
    }
)

_ZH_START_STOP_CHARS: frozenset[str] = frozenset(
    "的了和与为是也都很就把被将给跟及等或而但若如则即这那每各所之其该此第"
)
_ZH_END_STOP_CHARS: frozenset[str] = frozenset(
    "的了和与为是也都很就把被将给跟及等或而但若如则即着过吗呢吧啊呀这那每各所之其该此第"
)
# Standalone 1-char particle/locative tokens that must not bridge multi-token compounds,
# while remaining allowed inside intact multi-character jieba words (e.g. 在线, 红外, 双向, 响应时间).
_ZH_STANDALONE_PARTICLE_TOKENS: frozenset[str] = (
    _ZH_START_STOP_CHARS | _ZH_END_STOP_CHARS | frozenset("在以从由向对中上下内外里间")
)


@dataclass(slots=True)
class MinedTerm:
    term: str
    pinyin_full: str
    pinyin_initials: str
    frequency: int


@dataclass(slots=True)
class MinedCollocation:
    left_term: str
    right_term: str
    frequency: int


def compute_pinyin(term: str) -> tuple[str, str]:
    """Compute space-separated full pinyin and compact initials for Chinese/mixed terms.

    Pure non-CJK terms (such as ``RS-485`` or ``ISO 9001``) return ``("", "")`` so they
    never enter the Chinese homophone inverted index.
    """
    cleaned = term.strip()
    if not cleaned or not _CJK_RE.search(cleaned):
        return "", ""

    syllables = [
        part.strip().lower()
        for part in lazy_pinyin(cleaned, style=Style.NORMAL)
        if part.strip()
    ]
    initials = [
        part.strip().lower()
        for part in lazy_pinyin(cleaned, style=Style.FIRST_LETTER)
        if part.strip()
    ]
    return " ".join(syllables), "".join(initials)


def _strip_urls_and_emails(text: str) -> str:
    masked = _URL_RE.sub(lambda m: " " * len(m.group(0)), text)
    return _EMAIL_RE.sub(lambda m: " " * len(m.group(0)), masked)


def _extract_alnum_terms(texts: list[str], min_freq: int) -> dict[str, int]:
    tech_alnum_re = _get_tech_alnum_re()
    counts: Counter[str] = Counter()
    for text in texts:
        cleaned = _strip_urls_and_emails(text)
        for match in tech_alnum_re.finditer(cleaned):
            raw = _WHITESPACE_RE.sub(" ", match.group(0).strip())
            if len(raw) < 2:
                continue
            if _VERSION_RE.match(raw):
                continue
            low = raw.lower()
            if low in _EN_STOPWORDS or low in _SI_UNIT_STOPWORDS:
                continue
            counts[raw] += 1
    return {term: freq for term, freq in counts.items() if freq >= min_freq}


def _shannon_entropy(counter: Counter[str]) -> float:
    total = sum(counter.values())
    if total <= 1:
        return 0.0
    entropy = 0.0
    for count in counter.values():
        p = count / total
        entropy -= p * math.log(p)
    return entropy


def _extract_chinese_terms(texts: list[str], min_freq: int) -> dict[str, int]:
    ngram_counts: Counter[str] = Counter()
    left_neighbors: dict[str, Counter[str]] = defaultdict(Counter)
    right_neighbors: dict[str, Counter[str]] = defaultdict(Counter)
    jieba_single_words: set[str] = set()
    token_aligned_candidates: set[str] = set()
    total_cjk_chars = 0

    for text in texts:
        for span_match in _CJK_SPAN_RE.finditer(text):
            span = span_match.group(0)
            span_len = len(span)
            total_cjk_chars += span_len

            # Count 1..6 char n-grams and track neighbor chars for cohesion & entropy.
            for i in range(span_len):
                max_l = min(6, span_len - i)
                left_ch = span[i - 1] if i > 0 else "^"
                for length in range(1, max_l + 1):
                    gram = span[i : i + length]
                    ngram_counts[gram] += 1
                    if length >= 2:
                        right_ch = span[i + length] if i + length < span_len else "$"
                        left_neighbors[gram][left_ch] += 1
                        right_neighbors[gram][right_ch] += 1

            # Segment with jieba to record clean word boundaries & multi-token compounds.
            tokens = jieba.lcut(span)
            num_tokens = len(tokens)
            for idx, tok in enumerate(tokens):
                tok_len = len(tok)
                if (
                    2 <= tok_len <= 6
                    and tok not in _ZH_STOPWORDS
                    and tok[0] not in _ZH_START_STOP_CHARS
                    and tok[-1] not in _ZH_END_STOP_CHARS
                ):
                    jieba_single_words.add(tok)

                # Combine 2..4 consecutive jieba tokens whose joined length is 2..6 chars.
                # Stop chaining as soon as a stopword or standalone 1-char particle token is encountered.
                if tok in _ZH_STOPWORDS or (tok_len == 1 and tok in _ZH_STANDALONE_PARTICLE_TOKENS):
                    continue
                if tok[0] in _ZH_START_STOP_CHARS:
                    continue
                joined = tok
                prev_tok_len = tok_len
                for end_idx in range(idx + 1, min(num_tokens, idx + 4)):
                    next_tok = tokens[end_idx]
                    next_len = len(next_tok)
                    if next_tok in _ZH_STOPWORDS or (
                        next_len == 1 and next_tok in _ZH_STANDALONE_PARTICLE_TOKENS
                    ):
                        break
                    joined += next_tok
                    if len(joined) > 6:
                        break
                    # Avoid ending a multi-char compound on an orphaned single char
                    # (which usually slices the prefix of a following OOV term).
                    is_dangling_single = next_len == 1 and prev_tok_len >= 2
                    if (
                        len(joined) >= 2
                        and not is_dangling_single
                        and joined[-1] not in _ZH_END_STOP_CHARS
                        and joined not in _ZH_STOPWORDS
                    ):
                        token_aligned_candidates.add(joined)
                    prev_tok_len = next_len

    if total_cjk_chars < 2:
        return {}

    min_cohesion = min(10.0, max(2.0, total_cjk_chars / 25.0))
    raw_candidates: dict[str, int] = {}

    for gram, freq in ngram_counts.items():
        gram_len = len(gram)
        if gram_len < 2 or gram_len > 6 or freq < min_freq:
            continue
        if gram in _ZH_STOPWORDS:
            continue
        if gram[0] in _ZH_START_STOP_CHARS or gram[-1] in _ZH_END_STOP_CHARS:
            continue

        if gram in jieba_single_words:
            raw_candidates[gram] = freq
            continue

        # Compute internal cohesion: min P(w) / (P(u) * P(v)) across all binary splits.
        cohesion = min(
            (freq * total_cjk_chars)
            / (ngram_counts[gram[:split]] * ngram_counts[gram[split:]])
            for split in range(1, gram_len)
        )
        if gram in token_aligned_candidates:
            if cohesion >= min_cohesion:
                raw_candidates[gram] = freq
        elif freq >= max(3, min_freq) and cohesion >= 20.0:
            if (
                _shannon_entropy(left_neighbors[gram]) >= 0.5
                and _shannon_entropy(right_neighbors[gram]) >= 0.5
            ):
                raw_candidates[gram] = freq

    # Subsumption pruning: drop shorter candidates that almost exclusively appear inside
    # a longer accepted domain term.
    kept: dict[str, int] = {}
    ordered = sorted(raw_candidates.items(), key=lambda kv: (-len(kv[0]), -kv[1], kv[0]))
    for term, freq in ordered:
        subsumed = False
        for longer, longer_freq in kept.items():
            if len(longer) > len(term) and term in longer and longer_freq >= 0.85 * freq:
                subsumed = True
                break
        if not subsumed:
            kept[term] = freq

    return kept


def _is_ascii_alnum(ch: str) -> bool:
    return ch.isascii() and ch.isalnum()


def _extract_collocations(
    texts: list[str],
    accepted_terms: set[str],
    min_freq: int,
    max_gap: int = 10,
) -> list[MinedCollocation]:
    if len(accepted_terms) < 2:
        return []

    automaton = ahocorasick.Automaton()
    for term in accepted_terms:
        automaton.add_word(term, (len(term), term))
    automaton.make_automaton()

    colloc_counts: Counter[tuple[str, str]] = Counter()

    for text in texts:
        cleaned = _strip_urls_and_emails(text)
        for sentence in _SENTENCE_SPLIT_RE.split(cleaned):
            if len(sentence) < 4:
                continue
            raw_matches: list[tuple[int, int, str]] = []
            sent_len = len(sentence)
            for end_idx, (length, term) in automaton.iter(sentence):
                start = end_idx - length + 1
                end = end_idx + 1
                if _is_ascii_alnum(term[0]) and start > 0 and _is_ascii_alnum(sentence[start - 1]):
                    continue
                if _is_ascii_alnum(term[-1]) and end < sent_len and _is_ascii_alnum(sentence[end]):
                    continue
                raw_matches.append((start, end, term))

            if len(raw_matches) < 2:
                continue

            # Greedy non-overlapping longest-match selection from left to right.
            raw_matches.sort(key=lambda item: (item[0], -(item[1] - item[0]), item[2]))
            selected: list[tuple[int, int, str]] = []
            last_end = -1
            for start, end, term in raw_matches:
                if start >= last_end:
                    selected.append((start, end, term))
                    last_end = end

            for idx in range(len(selected) - 1):
                _, end1, left_term = selected[idx]
                start2, _, right_term = selected[idx + 1]
                gap = start2 - end1
                if left_term != right_term and 0 <= gap <= max_gap:
                    colloc_counts[(left_term, right_term)] += 1

    collocs = [
        MinedCollocation(left_term=left, right_term=right, frequency=freq)
        for (left, right), freq in colloc_counts.items()
        if freq >= min_freq
    ]
    collocs.sort(key=lambda item: (-item.frequency, item.left_term, item.right_term))
    return collocs


def extract_terms_and_collocations(
    texts: list[str],
    min_freq: int = 2,
) -> tuple[list[MinedTerm], list[MinedCollocation]]:
    """Extract technical alnum/standard terms, Chinese domain terms, and sentence collocations."""
    if min_freq < 1:
        raise ValueError("min_freq must be >= 1")

    non_empty = [t for t in texts if t and t.strip()]
    if not non_empty:
        return [], []

    alnum_terms = _extract_alnum_terms(non_empty, min_freq=min_freq)
    zh_terms = _extract_chinese_terms(non_empty, min_freq=min_freq)

    merged: dict[str, int] = dict(zh_terms)
    for term, freq in alnum_terms.items():
        merged[term] = max(merged.get(term, 0), freq)

    mined_terms: list[MinedTerm] = []
    for term, freq in merged.items():
        py_full, py_init = compute_pinyin(term)
        mined_terms.append(
            MinedTerm(
                term=term,
                pinyin_full=py_full,
                pinyin_initials=py_init,
                frequency=freq,
            )
        )
    mined_terms.sort(key=lambda item: (-item.frequency, -len(item.term), item.term))

    collocations = _extract_collocations(
        non_empty,
        accepted_terms=set(merged.keys()),
        min_freq=min_freq,
    )
    return mined_terms, collocations
