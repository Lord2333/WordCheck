from __future__ import annotations

import logging
import re
from bisect import bisect_right
from collections import Counter, defaultdict
from dataclasses import dataclass
from typing import Any, Literal

import ahocorasick
import jieba
from pypinyin import Style, lazy_pinyin

from app.corpus.miner import (
    _ZH_END_STOP_CHARS,
    _ZH_START_STOP_CHARS,
    _ZH_STOPWORDS,
    compute_pinyin,
    extract_terms_and_collocations,
)
from app.corpus.repository import CorpusRepository, ProfileRepository
from app.db.database import Database
from app.engine.builtin_data import BUILTIN_CONFUSIONS
from app.models.schemas import DocumentBlock, DraftIssue

# Keep CLI/test stderr silent when jieba initializes its dictionary.
jieba.setLogLevel(logging.ERROR)

_CJK_SPAN_RE = re.compile(r"[\u4e00-\u9fff]+")
_PURE_CJK_RE = re.compile(r"^[\u4e00-\u9fff]+$")
_SENTENCE_BOUNDARY_RE = re.compile(r"[。！？!?\n]+")

# Grammatical particles that should not trigger non-homophone boundary substitutions
# or interior insertion typos.
_GRAMMATICAL_PARTICLES: frozenset[str] = frozenset(
    "的了和与及或是在对为以从由将把被给等之其这那"
)
_INSERTION_MODIFIERS: frozenset[str] = _GRAMMATICAL_PARTICLES | frozenset(
    "新旧大小高低多双单全总各每本该原现主副非无未已再更最可应需"
)
# Guard chars for non-homophone boundary substitutions across all k >= 3
# (prevents valid contrasting compounds like 副控制器/该控制器/新数据库/低可靠性/多点故障).
_BOUNDARY_SUBSTITUTION_GUARD_CHARS: frozenset[str] = _INSERTION_MODIFIERS | frozenset(
    "上下内外前后左右"
)
# Guard chars for 2-char collocation-supported substitution slots
# (prevents phrases like 边缘计算网的特征 -> 网的 or 边缘计算网中 -> 网中).
_COLLOCATION_SUBSTITUTION_GUARD_CHARS: frozenset[str] = (
    _BOUNDARY_SUBSTITUTION_GUARD_CHARS | frozenset("中间")
)
# Productive Chinese technical compound affixes for 3-char non-homophone guard
# (e.g., prevents "数据库" from falsely flagging "数据集", or "控制器" -> "控制层").
_LEN3_PRODUCTIVE_AFFIXES: frozenset[str] = _GRAMMATICAL_PARTICLES | frozenset(
    "层面项端集类体型区度率值数点位化性组表图帧包流段链网站口线管卡盘池树栈堆环锁键域码版式"
    "上下内外前后左右多高大新旧主副总分全各每"
)

# Boundary stop characters prohibited at the start or end of Track A in-doc Tier 3 terms
# (blocks truncated/clause fragments like 应制定, 间设有, 山东分公司安, 于水).
_INDOC_TIER3_EDGE_STOP_CHARS: frozenset[str] = (
    _ZH_START_STOP_CHARS
    | _ZH_END_STOP_CHARS
    | _GRAMMATICAL_PARTICLES
    | frozenset("应将可按经向由从对于与及")
)
# Standalone 1-char particles/function chars allowed inside intact multi-word compositions
# exempted from Track A in-doc Tier 3 scanning (e.g. 其+设备, 建设+有, 应+指定).
_INDOC_COMPOSITION_PARTICLES: frozenset[str] = _INDOC_TIER3_EDGE_STOP_CHARS | frozenset("有")
# Boundary stop chars prohibited at the start or end of Track B 2-char OOV candidates.
_TRACK_B_OOV_EDGE_STOP_CHARS: frozenset[str] = _INDOC_TIER3_EDGE_STOP_CHARS | frozenset("中")

# Stopwords / function words excluded from real-word homophone flagging and in-doc term mining.
_REAL_WORD_STOPWORDS: frozenset[str] = _ZH_STOPWORDS | frozenset(
    {
        "可能", "能够", "于是", "然而", "其实", "实际上", "这些", "那些", "这个", "那个",
        "我们", "他们", "它们", "自己", "自身", "本身", "这里", "那里", "如何", "怎么",
        "什么", "为什么", "时候", "时间", "工作", "人员", "良好", "显著", "明显", "重要",
        "严重", "严格", "全面", "深入", "不断", "持续", "逐步", "进一步", "已经", "正在",
        "将会", "一直", "仍然", "还是", "或者", "以及", "不仅", "而且", "虽然",
        "但是", "如果", "只要", "只有", "无论", "不管", "即使", "既然", "因为", "所以",
    }
)

# Legitimate distinct-meaning Chinese homophone pairs that frequently coexist in
# technical/engineering reports and must never auto-flag each other as real-word typos.
_LEGITIMATE_HOMOPHONE_PAIRS: frozenset[frozenset[str]] = frozenset(
    frozenset(pair)
    for pair in (
        ("检测", "监测"),
        ("实验", "试验"),
        ("反应", "反映"),
        ("实时", "实施"),
        ("及时", "即时"),
        ("形式", "形势"),
        ("形式", "型式"),
        ("权利", "权力"),
        ("必须", "必需"),
        ("制定", "制订"),
        ("指定", "制定"),
        ("指定", "制订"),
        ("截至", "截止"),
        ("期间", "其间"),
        ("表明", "标明"),
        ("通信", "通讯"),
        ("连接", "联接"),
        ("记录", "纪录"),
        ("节点", "结点"),
        ("启动", "起动"),
        ("启用", "起用"),
        ("考察", "考查"),
        ("以致", "以至"),
        ("包含", "包涵"),
        ("度过", "渡过"),
        ("交代", "交待"),
        ("原型", "原形"),
        ("电机", "电极"),
        ("电厂", "电场"),
        ("配置", "配制"),
        ("集成", "继承"),
        ("分布", "分步"),
        ("元件", "原件"),
        ("在线", "再现"),
        ("极限", "基线"),
        ("合理", "合力"),
        ("工程", "公称"),
        ("工期", "供气"),
        ("全程", "全称"),
        ("试样", "式样"),
        ("定制", "定置"),
        ("定位", "定为"),
        ("剂量", "计量"),
        ("界面", "截面"),
        ("实例", "示例"),
        ("实例", "实力"),
        ("仪器", "一起"),
        ("工况", "工矿"),
        ("公用", "共用"),
        ("单机", "单击"),
        ("精度", "经度"),
        ("湿度", "适度"),
        ("原理", "远离"),
        ("气源", "起源"),
        ("实测", "施测"),
        ("应力", "盈利"),
        ("基建", "机件"),
        ("执业", "职业"),
        ("神志", "甚至"),
        ("资质", "制止"),
        ("审评", "审平"),
        ("评定", "平定"),
        ("预案", "原案"),
        ("现场", "现状"),
    )
)

_HIGH_FREQ_DICT_THRESHOLD = 200
_REAL_WORD_BOUNDARY_CUT_THRESHOLD = 50
_REAL_WORD_HIGH_FREQ_GUARD_THRESHOLD = 100
_REAL_WORD_MAX_HEADING_DISTANCE = 3
_REAL_WORD_DB_COLLOC_MAX_GAP = 2
_COLLOCATION_MAX_GAP = 12
_MAX_SCAN_TERM_LEN = 16

_BUILTIN_AUTOMATON: ahocorasick.Automaton | None = None
_BUILTIN_WRONG_SET: frozenset[str] = frozenset(
    wrong for wrong, canonical, _ in BUILTIN_CONFUSIONS if wrong and canonical and wrong != canonical
)


def normalize_fuzzy_syllable(syllable: str) -> str:
    """Normalize a Mandarin pinyin syllable for common fuzzy-pinyin confusions:

    - Retroflex vs. flat sibilants: ``zh/z``, ``ch/c``, ``sh/s``
    - Alveolar lateral vs. nasal: ``l/n``
    - Labiodental vs. velar fricative: ``f/h``
    - Front vs. back nasals: ``an/ang``, ``en/eng``, ``in/ing``
    """
    s = syllable.strip().lower()
    if not s:
        return s
    if s.startswith(("zh", "ch", "sh")):
        s = s[0] + s[2:]
    elif s.startswith("n"):
        s = "l" + s[1:]
    elif s.startswith("f"):
        s = "h" + s[1:]
    if s.endswith(("ang", "eng", "ing")):
        s = s[:-1]
    return s


def normalize_fuzzy_pinyin(syllables: tuple[str, ...] | list[str]) -> tuple[str, ...]:
    return tuple(normalize_fuzzy_syllable(syl) for syl in syllables)


def _get_builtin_automaton() -> ahocorasick.Automaton:
    global _BUILTIN_AUTOMATON
    if _BUILTIN_AUTOMATON is None:
        auto = ahocorasick.Automaton()
        for wrong, canonical, explanation in BUILTIN_CONFUSIONS:
            if wrong and canonical and wrong != canonical:
                auto.add_word(wrong, (wrong, canonical, explanation))
        auto.make_automaton()
        _BUILTIN_AUTOMATON = auto
    return _BUILTIN_AUTOMATON


def _get_jieba_freq() -> dict[str, int]:
    jieba.initialize()
    return jieba.dt.FREQ


def _is_ascii_boundary_valid(text: str, start: int, end: int) -> bool:
    if start > 0:
        first = text[start]
        prev = text[start - 1]
        if first.isascii() and prev.isascii():
            if first.isalpha() and prev.isalpha():
                return False
            if first.isdigit() and prev.isdigit():
                return False
    if end < len(text):
        last = text[end - 1]
        nxt = text[end]
        if last.isascii() and nxt.isascii():
            if last.isalpha() and nxt.isalpha():
                return False
            if last.isdigit() and nxt.isdigit():
                return False
    return True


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
    if not merged:
        return False
    idx = bisect_right(merged_starts, start)
    if idx > 0 and merged[idx - 1][1] > start:
        return True
    if idx < len(merged) and merged[idx][0] < end:
        return True
    return False


def _split_sentence_spans(text: str) -> tuple[list[tuple[int, int]], list[int]]:
    spans: list[tuple[int, int]] = []
    pos = 0
    for match in _SENTENCE_BOUNDARY_RE.finditer(text):
        if match.start() > pos:
            spans.append((pos, match.start()))
        pos = match.end()
    if pos < len(text):
        spans.append((pos, len(text)))
    if not spans:
        spans.append((0, len(text)))
    starts = [s[0] for s in spans]
    return spans, starts


def _sentence_for_offset(
    offset: int,
    sentences: list[tuple[int, int]],
    sentence_starts: list[int],
) -> tuple[int, int]:
    idx = bisect_right(sentence_starts, offset) - 1
    if idx < 0:
        idx = 0
    return sentences[idx]


def _build_word_automaton(words: set[str]) -> ahocorasick.Automaton | None:
    if not words:
        return None
    auto = ahocorasick.Automaton()
    for word in words:
        if word:
            auto.add_word(word, (len(word), word))
    if len(auto) == 0:
        return None
    auto.make_automaton()
    return auto


def _scan_word_automaton(
    text: str,
    automaton: ahocorasick.Automaton | None,
) -> list[tuple[int, int, str]]:
    if automaton is None or not text:
        return []
    hits: list[tuple[int, int, str]] = []
    for end_idx, (length, word) in automaton.iter(text):
        start = end_idx - length + 1
        end = end_idx + 1
        if _is_ascii_boundary_valid(text, start, end):
            hits.append((start, end, word))
    return hits


def _span_pinyin(span: str) -> list[str]:
    syllables = [s.strip().lower() for s in lazy_pinyin(span, style=Style.NORMAL)]
    if len(syllables) == len(span):
        return syllables
    # Defensive 1-to-1 fallback if any rare CJK char produced non-unit segmentation.
    out: list[str] = []
    for ch in span:
        parts = lazy_pinyin(ch, style=Style.NORMAL)
        out.append(parts[0].strip().lower() if parts else ch)
    return out


def _block_is_toc(block: DocumentBlock) -> bool:
    return bool((block.source_meta or {}).get("is_toc"))


def _canonical_edit(
    start: int,
    end: int,
    original: str,
    suggested: str,
) -> tuple[int, int, str, str]:
    """Trim identical prefix/suffix characters to get the minimal effective edit."""
    if not original or not suggested or original == suggested:
        return start, end, original, suggested
    o_len = len(original)
    s_len = len(suggested)
    prefix = 0
    max_prefix = min(o_len, s_len)
    while prefix < max_prefix and original[prefix] == suggested[prefix]:
        prefix += 1
    suffix = 0
    max_suffix = min(o_len - prefix, s_len - prefix)
    while (
        suffix < max_suffix
        and original[o_len - 1 - suffix] == suggested[s_len - 1 - suffix]
    ):
        suffix += 1
    return (
        start + prefix,
        end - suffix,
        original[prefix : o_len - suffix],
        suggested[prefix : s_len - suffix],
    )


def _is_legitimate_homophone_diff(cand: str, target: str) -> bool:
    """Return True if ``(cand, target)`` or its minimal differing compound window belongs to
    ``_LEGITIMATE_HOMOPHONE_PAIRS`` (e.g. 职业卫生监测 vs 职业卫生检测 -> 监测/检测,
    应制订 vs 应制定 -> 制订/制定).
    """
    if not cand or not target or cand == target:
        return False
    if frozenset((cand, target)) in _LEGITIMATE_HOMOPHONE_PAIRS:
        return True

    diff_start, _diff_end, orig_sub, targ_sub = _canonical_edit(0, len(cand), cand, target)
    if orig_sub and targ_sub and frozenset((orig_sub, targ_sub)) in _LEGITIMATE_HOMOPHONE_PAIRS:
        return True

    if len(cand) == len(target) and len(orig_sub) == 1:
        p = diff_start
        if p + 2 <= len(cand):
            if frozenset((cand[p : p + 2], target[p : p + 2])) in _LEGITIMATE_HOMOPHONE_PAIRS:
                return True
        if p - 1 >= 0:
            if frozenset((cand[p - 1 : p + 1], target[p - 1 : p + 1])) in _LEGITIMATE_HOMOPHONE_PAIRS:
                return True
    return False


def _prune_subsumed_fragments(
    term_counts: dict[str, int],
    freq_map: dict[str, int],
) -> dict[str, int]:
    """Prune truncated fragment terms whose occurrences are almost entirely subsumed by longer
    candidate terms (e.g. 害因素 ⊂ 危害因素+有害因素, 球温度 ⊂ 湿球温度, 器设备 ⊂ 仪器设备,
    衣室 ⊂ 更衣室+存衣室, 产运行 ⊂ 生产运行, 于水 ⊂ 溶于水).
    """
    if len(term_counts) <= 1:
        return {k: v for k, v in term_counts.items() if v > 0}

    items_by_len: dict[int, list[tuple[str, int]]] = defaultdict(list)
    for term, count in term_counts.items():
        if count > 0:
            items_by_len[len(term)].append((term, count))
    lengths = sorted(items_by_len.keys())

    pruned: dict[str, int] = {}
    for term, count in term_counts.items():
        if count <= 0:
            continue
        t_len = len(term)
        jfreq = freq_map.get(term) or 0

        supers: list[tuple[str, int]] = []
        for longer_len in lengths:
            if longer_len <= t_len:
                continue
            for longer_term, longer_count in items_by_len[longer_len]:
                if term in longer_term:
                    supers.append((longer_term, longer_count))

        if not supers:
            pruned[term] = count
            continue

        # Prune unregistered OOV fragments (jfreq == 0) or degenerate rare dict fragments
        # (e.g. '衣室' jfreq=3) subsumed by a substantially stronger dict word ('更衣室' jfreq=48).
        is_rare_dict_frag = 0 < jfreq <= 10 and any(
            (freq_map.get(longer_term) or 0) >= max(10, jfreq * 2)
            for longer_term, _ in supers
        )
        if jfreq > 0 and not is_rare_dict_frag:
            pruned[term] = count
            continue

        max_single = max(longer_count for _, longer_count in supers)
        subsuming_support = max_single

        # For edge-truncated OOV fragments (leading/trailing 1-char orphan token such as
        # 害|因素, 职业病|防, 焊|操作) or rare dict fragments (衣室), sum disjoint immediate-neighbor
        # superstrings so multi-prefix/suffix fragments are pruned without overcounting.
        toks = list(jieba.cut(term, HMM=False)) if jfreq == 0 else []
        left_truncated = is_rare_dict_frag or (bool(toks) and len(toks[0]) == 1)
        right_truncated = is_rare_dict_frag or (bool(toks) and len(toks[-1]) == 1)
        if left_truncated or right_truncated:
            left_ext_best: dict[str, int] = {}
            right_ext_best: dict[str, int] = {}
            for longer_term, longer_count in supers:
                pos = longer_term.find(term)
                while pos != -1:
                    if left_truncated and pos > 0:
                        lch = longer_term[pos - 1]
                        if longer_count > left_ext_best.get(lch, 0):
                            left_ext_best[lch] = longer_count
                    end_pos = pos + t_len
                    if right_truncated and end_pos < len(longer_term):
                        rch = longer_term[end_pos]
                        if longer_count > right_ext_best.get(rch, 0):
                            right_ext_best[rch] = longer_count
                    pos = longer_term.find(term, pos + 1)
            subsuming_support = max(
                max_single,
                sum(left_ext_best.values()),
                sum(right_ext_best.values()),
            )

        if count <= 1.25 * subsuming_support:
            continue

        pruned[term] = count

    return pruned


def _is_composed_of_intact_words_and_particles(
    i: int,
    j: int,
    cjk_info: _CjkSpanInfo,
) -> bool:
    """Return True if zero-cut ``span[i:j]`` consists solely of intact ``len >= 2``
    jieba dictionary words and/or standalone 1-char grammatical particles/function chars."""
    pos = i
    tok_end = cjk_info.tok_end
    tok_freq = cjk_info.tok_freq
    span = cjk_info.span
    while pos < j:
        end_pos = tok_end[pos]
        if end_pos > j:
            return False
        if end_pos - pos >= 2:
            if tok_freq[pos] <= 0:
                return False
        else:
            if span[pos] not in _INDOC_COMPOSITION_PARTICLES:
                return False
        pos = end_pos
    return True


def _is_content_zh_token(tok: str) -> bool:
    return (
        2 <= len(tok) <= 6
        and tok not in _REAL_WORD_STOPWORDS
        and tok[0] not in _ZH_START_STOP_CHARS
        and tok[-1] not in _ZH_END_STOP_CHARS
    )


def _tokenize_block_cjk_spans(
    text: str,
    freq_map: dict[str, int],
) -> tuple[list[_CjkSpanInfo], list[int]]:
    cjk_spans: list[_CjkSpanInfo] = []
    cjk_span_starts: list[int] = []
    for match in _CJK_SPAN_RE.finditer(text):
        span = match.group(0)
        if len(span) < 2:
            continue
        base = match.start()
        span_len = len(span)
        tok_start = [0] * span_len
        tok_end = [0] * span_len
        tok_freq = [0] * span_len
        tok_id = [0] * span_len
        pos = 0
        for tid, tok in enumerate(jieba.cut(span, HMM=False)):
            end_pos = pos + len(tok)
            t_freq = (freq_map.get(tok) or 0) if len(tok) >= 2 else 0
            for idx in range(pos, end_pos):
                tok_start[idx] = pos
                tok_end[idx] = end_pos
                tok_freq[idx] = t_freq
                tok_id[idx] = tid
            pos = end_pos
        cjk_spans.append(
            _CjkSpanInfo(
                base=base,
                span=span,
                tok_start=tok_start,
                tok_end=tok_end,
                tok_freq=tok_freq,
                tok_id=tok_id,
            )
        )
        cjk_span_starts.append(base)
    return cjk_spans, cjk_span_starts


def _iter_span_tokens(info: _CjkSpanInfo) -> list[str]:
    tokens: list[str] = []
    pos = 0
    span_len = len(info.span)
    while pos < span_len:
        end_pos = info.tok_end[pos]
        tokens.append(info.span[pos:end_pos])
        pos = end_pos
    return tokens


def _builtin_crosses_dict_words(
    start: int,
    end: int,
    cjk_spans: list[_CjkSpanInfo],
    cjk_span_starts: list[int],
) -> bool:
    """Avoid flagging 2-char/3-char builtin typos that cut into intact dictionary words or
    straddle multi-char dictionary words (e.g. '按装置分类' -> '按装', '排放大气' -> '放大气',
    '反应推动' -> '反应推', '稳压气罐' -> '稳压气', '完整姓名' -> '完整姓').

    4+-char builtin typos are never exempted here so extended compounds like '配制文件系统'
    or '窜改数据库' are always detected.
    """
    if (end - start) not in (2, 3) or not cjk_spans:
        return False
    idx = bisect_right(cjk_span_starts, start) - 1
    if idx < 0:
        return False
    info = cjk_spans[idx]
    rel_start = start - info.base
    rel_end = end - info.base
    span_len = len(info.span)
    if rel_start < 0 or rel_end > span_len:
        return False

    # Completely inside a single longer dictionary word
    if (
        info.tok_id[rel_start] == info.tok_id[rel_end - 1]
        and info.tok_freq[rel_start] > 0
        and (info.tok_end[rel_start] - info.tok_start[rel_start]) > (rel_end - rel_start)
    ):
        return True

    left_cut = info.tok_freq[rel_start] if info.tok_start[rel_start] < rel_start else 0
    right_cut = (
        info.tok_freq[rel_end]
        if (rel_end < span_len and info.tok_start[rel_end] < rel_end)
        else 0
    )
    if (
        (left_cut > 0 and right_cut > 0)
        or left_cut >= _HIGH_FREQ_DICT_THRESHOLD
        or right_cut >= _HIGH_FREQ_DICT_THRESHOLD
    ):
        return True

    # Any boundary cut when every character of the match belongs to intact multi-char dict words
    return (left_cut > 0 or right_cut > 0) and all(
        info.tok_freq[pos] > 0 for pos in range(rel_start, rel_end)
    )


def _find_active_builtin_typo_spans(
    text: str,
    cjk_spans: list[_CjkSpanInfo],
    cjk_span_starts: list[int],
    builtin_automaton: ahocorasick.Automaton,
) -> list[tuple[int, int]]:
    """Return merged ``(start, end)`` spans of active (non-boundary-crossing) builtin typos."""
    raw_spans: list[tuple[int, int]] = []
    for end_idx, (wrong, _canonical, _explanation) in builtin_automaton.iter(text):
        start = end_idx - len(wrong) + 1
        end = end_idx + 1
        if len(wrong) in (2, 3) and _builtin_crosses_dict_words(
            start, end, cjk_spans, cjk_span_starts
        ):
            continue
        raw_spans.append((start, end))
    return _merge_spans(raw_spans)


def _term_has_active_builtin_typo(
    term: str,
    freq_map: dict[str, int],
    builtin_automaton: ahocorasick.Automaton,
) -> bool:
    """Return True if ``term`` is a builtin typo or an OOV compound containing an active
    (non-boundary-crossing) builtin typo."""
    if term in _BUILTIN_WRONG_SET:
        return True
    if (freq_map.get(term) or 0) > 0:
        return False
    builtin_hits = list(builtin_automaton.iter(term))
    if not builtin_hits:
        return False
    term_spans, term_span_starts = _tokenize_block_cjk_spans(term, freq_map)
    return bool(
        _find_active_builtin_typo_spans(
            term, term_spans, term_span_starts, builtin_automaton
        )
    )


def extract_indoc_high_freq_terms(
    blocks: list[DocumentBlock],
    min_freq: int = 2,
) -> dict[str, int]:
    """Extract high-frequency in-document pure-CJK Chinese terms (``freq >= min_freq``).

    Skips TOC blocks (``source_meta.get("is_toc")``) and empty/pure-image blocks.
    Excludes builtin typos, active builtin typo spans, boundary-sliced OOV fragments, and
    subsumed truncated fragments (via ``_prune_subsumed_fragments``) while preserving valid
    compounds and domain base terms (e.g., ``涂敷`` inside ``电极涂敷``).
    """
    if min_freq < 1:
        raise ValueError("min_freq must be >= 1")
    if not blocks:
        return {}

    non_toc_texts: list[str] = [
        block.text
        for block in blocks
        if block.text and block.text.strip() and not _block_is_toc(block)
    ]
    if not non_toc_texts:
        return {}

    freq_map = _get_jieba_freq()
    builtin_automaton = _get_builtin_automaton()

    sanitized_texts: list[str] = []
    tok_counter: Counter[str] = Counter()
    aligned_ngram_counts: Counter[str] = Counter()
    for text in non_toc_texts:
        cjk_spans, cjk_span_starts = _tokenize_block_cjk_spans(text, freq_map)
        typo_spans = _find_active_builtin_typo_spans(
            text, cjk_spans, cjk_span_starts, builtin_automaton
        )
        typo_starts = [s[0] for s in typo_spans]

        if typo_spans:
            parts: list[str] = []
            cursor = 0
            for s, e in typo_spans:
                if s > cursor:
                    parts.append(text[cursor:s])
                parts.append(" ")
                cursor = e
            if cursor < len(text):
                parts.append(text[cursor:])
            sanitized = "".join(parts)
        else:
            sanitized = text
        if sanitized.strip():
            sanitized_texts.append(sanitized)

        # Keep high-frequency jieba content tokens and track boundary-aligned n-grams
        # outside active builtin typo spans.
        for info in cjk_spans:
            span = info.span
            span_len = len(span)
            tok_start = info.tok_start
            base = info.base

            for i in range(span_len):
                if tok_start[i] != i:
                    continue
                max_l = min(6, span_len - i)
                for length in range(2, max_l + 1):
                    end_pos = i + length
                    if end_pos == span_len or tok_start[end_pos] == end_pos:
                        if not _overlaps_merged(
                            base + i, base + end_pos, typo_spans, typo_starts
                        ):
                            aligned_ngram_counts[span[i:end_pos]] += 1

            pos = 0
            while pos < span_len:
                end_pos = info.tok_end[pos]
                tok = span[pos:end_pos]
                abs_start = base + pos
                abs_end = base + end_pos
                if _is_content_zh_token(tok) and not _overlaps_merged(
                    abs_start, abs_end, typo_spans, typo_starts
                ):
                    tok_counter[tok] += 1
                pos = end_pos

    counts: dict[str, int] = {}
    if sanitized_texts:
        mined_terms, _ = extract_terms_and_collocations(sanitized_texts, min_freq=min_freq)
        for item in mined_terms:
            term = item.term
            if not (
                2 <= len(term) <= 6
                and item.frequency >= min_freq
                and _PURE_CJK_RE.match(term)
                and term not in _REAL_WORD_STOPWORDS
                and not _term_has_active_builtin_typo(
                    term, freq_map, builtin_automaton
                )
            ):
                continue
            if (freq_map.get(term) or 0) == 0:
                if (
                    term[0] in _INDOC_TIER3_EDGE_STOP_CHARS
                    or term[-1] in _INDOC_TIER3_EDGE_STOP_CHARS
                    or aligned_ngram_counts.get(term, 0) < min_freq
                ):
                    continue
            counts[term] = item.frequency

    for tok, freq in tok_counter.items():
        if freq >= min_freq and not _term_has_active_builtin_typo(
            tok, freq_map, builtin_automaton
        ):
            counts[tok] = max(counts.get(tok, 0), freq)

    counts = _prune_subsumed_fragments(counts, freq_map)
    return dict(sorted(counts.items(), key=lambda kv: (-kv[1], -len(kv[0]), kv[0])))


@dataclass(slots=True)
class _LexiconEntry:
    term: str
    pinyin_tuple: tuple[str, ...]
    fuzzy_tuple: tuple[str, ...]
    is_domain: bool
    is_manual: bool
    frequency: int
    doc_frequency: int
    is_indoc: bool = False

    def rank_tuple(self, match_quality: int) -> tuple[int, int, int, int, int, int]:
        return (
            match_quality,
            0 if self.is_indoc else 1,
            1 if self.is_domain else 0,
            1 if self.is_manual else 0,
            self.frequency,
            self.doc_frequency,
        )


@dataclass(slots=True)
class _Candidate:
    tier: int  # 1=domain_rule, 2=global_rule, 3=lexicon_term, 4=builtin
    start: int
    end: int
    original_text: str
    suggested_text: str
    category: str
    severity: Literal["error", "warning", "info"]
    reason: str
    confidence: float
    rule_code: str
    priority_score: tuple[int, int, int, int, int, int]
    is_indoc_target: bool = False


@dataclass(slots=True)
class _CjkSpanInfo:
    base: int
    span: str
    tok_start: list[int]
    tok_end: list[int]
    tok_freq: list[int]
    tok_id: list[int]


@dataclass(slots=True)
class _LoadedProfileIndex:
    whitelist_set: set[str]
    whitelist_automaton: ahocorasick.Automaton | None
    confusion_automaton: ahocorasick.Automaton | None
    confusion_wrong_set: set[str]
    exact_term_set: set[str]
    exact_lexicon_automaton: ahocorasick.Automaton | None
    exact_pinyin_index: dict[tuple[str, ...], list[_LexiconEntry]]
    fuzzy_pinyin_index: dict[tuple[str, ...], list[_LexiconEntry]]
    delete1_sub_by_len: dict[int, dict[str, list[tuple[int, _LexiconEntry]]]]
    delete1_del_by_len: dict[int, dict[str, list[tuple[int, _LexiconEntry]]]]
    exact_cjk_by_len: dict[int, dict[str, _LexiconEntry]]
    transpose1_by_len: dict[int, dict[str, list[_LexiconEntry]]]
    two_char_colloc_delete1: dict[str, list[tuple[int, _LexiconEntry]]]
    two_char_colloc_transpose: dict[str, list[_LexiconEntry]]
    colloc_left_to_rights: dict[str, set[str]]
    colloc_right_to_lefts: dict[str, set[str]]
    scan_lengths: list[int]
    has_lexicon_matchers: bool


@dataclass(slots=True)
class _InDocOverlay:
    doc_ngram_counts: dict[str, int]
    heading_terms: set[str]
    indoc_term_set: set[str]
    indoc_context_exact_pinyin: dict[tuple[str, ...], list[_LexiconEntry]]
    indoc_context_fuzzy_pinyin: dict[tuple[str, ...], list[_LexiconEntry]]
    indoc_tier3_exact_pinyin: dict[tuple[str, ...], list[_LexiconEntry]]
    indoc_tier3_fuzzy_pinyin: dict[tuple[str, ...], list[_LexiconEntry]]
    indoc_colloc_left_to_rights: dict[str, set[str]]
    indoc_colloc_right_to_lefts: dict[str, set[str]]
    indoc_weak_pairs: set[tuple[str, str]]
    scan_lengths: list[int]
    has_matchers: bool
    block_cjk_spans: dict[str, tuple[list[_CjkSpanInfo], list[int]]]


class LexiconChecker:
    """Layer 1 offline lexicon, homophone/fuzzy-pinyin, edit-distance=1, and confusion checker."""

    def __init__(self, db: Database) -> None:
        self.db = db
        self._corpus_repo = CorpusRepository(db)
        self._profile_repo = ProfileRepository(db)

    def _load_profile_index(self, profile_id: str) -> _LoadedProfileIndex:
        profile = self._profile_repo.get_profile(profile_id)
        tag_ids: list[str] = list(profile.get("tag_ids") or [])

        terms = (
            self._corpus_repo.list_terms(tag_ids=tag_ids, active_only=True)
            if tag_ids
            else []
        )
        rules = (
            self._corpus_repo.list_confusion_rules(tag_ids=tag_ids, active_only=True)
            if tag_ids
            else []
        )
        collocations = (
            self._corpus_repo.list_collocations(tag_ids=tag_ids, limit=10000)
            if tag_ids
            else []
        )

        # 1. Whitelist (highest precedence across all bound tags)
        whitelist_set: set[str] = {
            row["term"]
            for row in terms
            if row["term_type"] == "whitelist" and row["term"]
        }
        whitelist_automaton = _build_word_automaton(whitelist_set)

        # 2. Explicit confusion rules: Tier 1 (domain) and Tier 2 (global)
        rules_by_wrong: dict[str, list[tuple[int, dict[str, Any]]]] = defaultdict(list)
        for rule in rules:
            wrong = rule["wrong_text"]
            if not wrong:
                continue
            tier = 2 if rule["tag_id"] == "global" else 1
            rules_by_wrong[wrong].append((tier, rule))

        confusion_automaton: ahocorasick.Automaton | None = None
        if rules_by_wrong:
            confusion_automaton = ahocorasick.Automaton()
            for wrong, entries in rules_by_wrong.items():
                confusion_automaton.add_word(wrong, (wrong, entries))
            confusion_automaton.make_automaton()

        # 3. Historical collocations
        colloc_left_to_rights: dict[str, set[str]] = defaultdict(set)
        colloc_right_to_lefts: dict[str, set[str]] = defaultdict(set)
        colloc_terms: set[str] = set()
        for col in collocations:
            if col["frequency"] <= 0:
                continue
            left = col["left_term"]
            right = col["right_term"]
            if left and right:
                colloc_left_to_rights[left].add(right)
                colloc_right_to_lefts[right].add(left)
                colloc_terms.add(left)
                colloc_terms.add(right)

        # 4. Active lexicon terms (auto_mined / manual_standard, len >= 2)
        dedup_terms: dict[str, dict[str, Any]] = {}
        for row in terms:
            if row["term_type"] not in ("auto_mined", "manual_standard"):
                continue
            term = row["term"]
            if len(term) < 2:
                continue
            if row["term_type"] == "auto_mined" and row["frequency"] <= 0:
                continue

            is_domain = row["tag_id"] != "global"
            is_manual = row["term_type"] == "manual_standard"
            existing = dedup_terms.get(term)
            if existing is None:
                dedup_terms[term] = {
                    "term": term,
                    "pinyin_full": row["pinyin_full"],
                    "is_domain": is_domain,
                    "is_manual": is_manual,
                    "frequency": row["frequency"],
                    "doc_frequency": row["doc_frequency"],
                }
            else:
                existing["is_domain"] = existing["is_domain"] or is_domain
                existing["is_manual"] = existing["is_manual"] or is_manual
                existing["frequency"] = max(existing["frequency"], row["frequency"])
                existing["doc_frequency"] = max(
                    existing["doc_frequency"], row["doc_frequency"]
                )
                if not existing["pinyin_full"] and row["pinyin_full"]:
                    existing["pinyin_full"] = row["pinyin_full"]

        exact_term_set: set[str] = set(dedup_terms.keys())
        exact_lexicon_automaton = _build_word_automaton(exact_term_set | colloc_terms)

        exact_pinyin_index: dict[tuple[str, ...], list[_LexiconEntry]] = defaultdict(list)
        fuzzy_pinyin_index: dict[tuple[str, ...], list[_LexiconEntry]] = defaultdict(list)
        delete1_sub_by_len: dict[int, dict[str, list[tuple[int, _LexiconEntry]]]] = defaultdict(
            lambda: defaultdict(list)
        )
        delete1_del_by_len: dict[int, dict[str, list[tuple[int, _LexiconEntry]]]] = defaultdict(
            lambda: defaultdict(list)
        )
        exact_cjk_by_len: dict[int, dict[str, _LexiconEntry]] = defaultdict(dict)
        transpose1_by_len: dict[int, dict[str, list[_LexiconEntry]]] = defaultdict(
            lambda: defaultdict(list)
        )
        two_char_colloc_delete1: dict[str, list[tuple[int, _LexiconEntry]]] = defaultdict(list)
        two_char_colloc_transpose: dict[str, list[_LexiconEntry]] = defaultdict(list)
        scan_length_set: set[int] = set()

        for item in dedup_terms.values():
            term = item["term"]
            term_len = len(term)
            if term_len > _MAX_SCAN_TERM_LEN or not _PURE_CJK_RE.match(term):
                continue

            py_raw = (item["pinyin_full"] or "").strip()
            syls = [s.lower() for s in py_raw.split()] if py_raw else []
            if len(syls) != term_len:
                computed_full, _ = compute_pinyin(term)
                syls = [s.lower() for s in computed_full.split()]
            if len(syls) != term_len:
                syls = _span_pinyin(term)

            py_tuple = tuple(syls)
            fuzzy_tuple = normalize_fuzzy_pinyin(py_tuple)
            entry = _LexiconEntry(
                term=term,
                pinyin_tuple=py_tuple,
                fuzzy_tuple=fuzzy_tuple,
                is_domain=bool(item["is_domain"]),
                is_manual=bool(item["is_manual"]),
                frequency=int(item["frequency"]),
                doc_frequency=int(item["doc_frequency"]),
            )

            exact_pinyin_index[py_tuple].append(entry)
            fuzzy_pinyin_index[fuzzy_tuple].append(entry)
            exact_cjk_by_len[term_len][term] = entry
            scan_length_set.add(term_len)

            if term_len >= 3:
                # Substitution keys (same length)
                sub_bucket = delete1_sub_by_len[term_len]
                for p in range(term_len):
                    sub_bucket[term[:p] + term[p + 1 :]].append((p, entry))
                # Adjacent transposition keys (same length)
                trans_bucket = transpose1_by_len[term_len]
                for p in range(term_len - 1):
                    if term[p] != term[p + 1]:
                        swapped = term[:p] + term[p + 1] + term[p] + term[p + 2 :]
                        trans_bucket[swapped].append(entry)
                # Interior insertion scan length (cand has len = term_len + 1)
                if term_len + 1 <= _MAX_SCAN_TERM_LEN + 1:
                    scan_length_set.add(term_len + 1)
            if term_len >= 5:
                # Interior deletion keys (cand has len = term_len - 1 >= 4)
                del_bucket = delete1_del_by_len[term_len - 1]
                for p in range(1, term_len - 1):
                    del_bucket[term[:p] + term[p + 1 :]].append((p, entry))
                scan_length_set.add(term_len - 1)
            if term_len == 2 and term in colloc_terms:
                # Review Focus #5: 2-char edit-distance=1 ONLY indexed for collocated terms
                two_char_colloc_delete1[term[1]].append((0, entry))
                two_char_colloc_delete1[term[0]].append((1, entry))
                if term[0] != term[1]:
                    two_char_colloc_transpose[term[1] + term[0]].append(entry)

        return _LoadedProfileIndex(
            whitelist_set=whitelist_set,
            whitelist_automaton=whitelist_automaton,
            confusion_automaton=confusion_automaton,
            confusion_wrong_set=set(rules_by_wrong.keys()),
            exact_term_set=exact_term_set,
            exact_lexicon_automaton=exact_lexicon_automaton,
            exact_pinyin_index=dict(exact_pinyin_index),
            fuzzy_pinyin_index=dict(fuzzy_pinyin_index),
            delete1_sub_by_len={k: dict(v) for k, v in delete1_sub_by_len.items()},
            delete1_del_by_len={k: dict(v) for k, v in delete1_del_by_len.items()},
            exact_cjk_by_len={k: dict(v) for k, v in exact_cjk_by_len.items()},
            transpose1_by_len={k: dict(v) for k, v in transpose1_by_len.items()},
            two_char_colloc_delete1=dict(two_char_colloc_delete1),
            two_char_colloc_transpose=dict(two_char_colloc_transpose),
            colloc_left_to_rights=dict(colloc_left_to_rights),
            colloc_right_to_lefts=dict(colloc_right_to_lefts),
            scan_lengths=sorted(scan_length_set),
            has_lexicon_matchers=bool(scan_length_set),
        )

    def _build_indoc_overlay(
        self,
        blocks: list[DocumentBlock],
        index: _LoadedProfileIndex,
        freq_map: dict[str, int] | None = None,
    ) -> _InDocOverlay:
        """Mine in-document high-frequency/heading terms, adjacent collocations, and 2-6 n-gram
        counts, split cleanly into Track B (context-gated 2-4 char) and Track A (4-layer purified
        3-6 char zero-cut Tier 3) channels."""
        resolved_freq_map = _get_jieba_freq() if freq_map is None else freq_map
        builtin_automaton = _get_builtin_automaton()

        doc_ngram_counts: Counter[str] = Counter()
        aligned_ngram_counts: Counter[str] = Counter()
        token_counts: Counter[str] = Counter()
        adj_pair_counts: Counter[tuple[str, str]] = Counter()
        heading_terms: set[str] = set()
        heading_pairs: set[tuple[str, str]] = set()
        block_cjk_spans: dict[str, tuple[list[_CjkSpanInfo], list[int]]] = {}
        non_toc_texts: list[str] = []

        for block in blocks:
            if not block.text or not block.text.strip():
                continue
            if _block_is_toc(block):
                continue

            non_toc_texts.append(block.text)
            cjk_spans, cjk_span_starts = _tokenize_block_cjk_spans(block.text, resolved_freq_map)
            block_cjk_spans[block.block_id] = (cjk_spans, cjk_span_starts)
            is_heading = block.block_type == "heading"

            for info in cjk_spans:
                span = info.span
                span_len = len(span)
                tok_start = info.tok_start
                for i in range(span_len):
                    starts_aligned = tok_start[i] == i
                    max_l = min(6, span_len - i)
                    for length in range(2, max_l + 1):
                        end_pos = i + length
                        gram = span[i:end_pos]
                        doc_ngram_counts[gram] += 1
                        if starts_aligned and (
                            end_pos == span_len or tok_start[end_pos] == end_pos
                        ):
                            aligned_ngram_counts[gram] += 1

                tokens = _iter_span_tokens(info)
                prev_content_tok: str | None = None
                for tok in tokens:
                    if _is_content_zh_token(tok):
                        token_counts[tok] += 1
                        if is_heading:
                            heading_terms.add(tok)
                        if prev_content_tok is not None:
                            pair = (prev_content_tok, tok)
                            adj_pair_counts[pair] += 1
                            if is_heading:
                                heading_pairs.add(pair)
                                compound = prev_content_tok + tok
                                if 4 <= len(compound) <= 6 and compound not in _REAL_WORD_STOPWORDS:
                                    heading_terms.add(compound)
                        prev_content_tok = tok
                    else:
                        prev_content_tok = None

        indoc_candidates: dict[str, int] = {}
        mined_collocs = []
        if non_toc_texts:
            mined_terms, mined_collocs = extract_terms_and_collocations(non_toc_texts, min_freq=2)
            for item in mined_terms:
                term = item.term
                if (
                    2 <= len(term) <= 6
                    and item.frequency >= 2
                    and _PURE_CJK_RE.match(term)
                    and term not in _REAL_WORD_STOPWORDS
                ):
                    indoc_candidates[term] = max(doc_ngram_counts.get(term, 0), item.frequency)

        for tok, freq in token_counts.items():
            if freq >= 2:
                indoc_candidates[tok] = max(
                    indoc_candidates.get(tok, 0),
                    doc_ngram_counts.get(tok, 0),
                    freq,
                )

        for hterm in heading_terms:
            if hterm not in _REAL_WORD_STOPWORDS:
                indoc_candidates[hterm] = max(
                    indoc_candidates.get(hterm, 0),
                    doc_ngram_counts.get(hterm, 0),
                    1,
                )

        # Build purification Layer 3: prune truncated fragments subsumed by longer terms.
        indoc_candidates = _prune_subsumed_fragments(indoc_candidates, resolved_freq_map)

        indoc_context_exact_pinyin: dict[tuple[str, ...], list[_LexiconEntry]] = defaultdict(list)
        indoc_context_fuzzy_pinyin: dict[tuple[str, ...], list[_LexiconEntry]] = defaultdict(list)
        indoc_tier3_exact_pinyin: dict[tuple[str, ...], list[_LexiconEntry]] = defaultdict(list)
        indoc_tier3_fuzzy_pinyin: dict[tuple[str, ...], list[_LexiconEntry]] = defaultdict(list)
        indoc_term_set: set[str] = set()
        overlay_scan_lengths: set[int] = set()

        for term, freq in indoc_candidates.items():
            term_len = len(term)
            if term_len < 2 or term_len > _MAX_SCAN_TERM_LEN:
                continue
            if (
                term in index.exact_term_set
                or term in index.whitelist_set
                or term in _REAL_WORD_STOPWORDS
                or term in _BUILTIN_WRONG_SET
                or term in index.confusion_wrong_set
            ):
                continue

            py_tuple = tuple(_span_pinyin(term))
            if len(py_tuple) != term_len:
                continue
            fuzzy_tuple = normalize_fuzzy_pinyin(py_tuple)

            is_dict_word = (resolved_freq_map.get(term) or 0) > 0
            # Never mine repeated draft typos that shadow existing DB lexicon terms or builtins.
            if not is_dict_word:
                if (
                    py_tuple in index.exact_pinyin_index
                    or fuzzy_tuple in index.fuzzy_pinyin_index
                ):
                    continue
                if _term_has_active_builtin_typo(
                    term, resolved_freq_map, builtin_automaton
                ):
                    continue

            aligned_cnt = aligned_ngram_counts.get(term, 0)
            in_heading = term in heading_terms
            is_heading_compound = in_heading and term_len >= 4

            entry = _LexiconEntry(
                term=term,
                pinyin_tuple=py_tuple,
                fuzzy_tuple=fuzzy_tuple,
                is_domain=False,
                is_manual=False,
                frequency=freq,
                doc_frequency=1,
                is_indoc=True,
            )

            added = False

            # Track B (context-gated channel): 2..4 char in-doc terms (real words or aligned OOV).
            if 2 <= term_len <= 4:
                context_aligned_ok = is_dict_word or aligned_cnt >= (1 if in_heading else 2)
                if context_aligned_ok:
                    indoc_context_exact_pinyin[py_tuple].append(entry)
                    if term_len >= 3 and freq >= 2:
                        indoc_context_fuzzy_pinyin[fuzzy_tuple].append(entry)
                    added = True

            # Track A (zero-cut Tier 3 OOV channel): 4-layer build purification (3..6 char only).
            if (
                3 <= term_len <= 6
                and (freq >= 2 or is_heading_compound)
                and term[0] not in _INDOC_TIER3_EDGE_STOP_CHARS
                and term[-1] not in _INDOC_TIER3_EDGE_STOP_CHARS
                and aligned_cnt >= (1 if is_heading_compound else 2)
            ):
                indoc_tier3_exact_pinyin[py_tuple].append(entry)
                if freq >= 2:
                    indoc_tier3_fuzzy_pinyin[fuzzy_tuple].append(entry)
                added = True

            if added:
                indoc_term_set.add(term)
                overlay_scan_lengths.add(term_len)

        indoc_colloc_left_to_rights: dict[str, set[str]] = defaultdict(set)
        indoc_colloc_right_to_lefts: dict[str, set[str]] = defaultdict(set)
        indoc_weak_pairs: set[tuple[str, str]] = set()

        for (left_tok, right_tok), count in adj_pair_counts.items():
            if count >= 2 or (left_tok, right_tok) in heading_pairs:
                indoc_colloc_left_to_rights[left_tok].add(right_tok)
                indoc_colloc_right_to_lefts[right_tok].add(left_tok)
            elif count == 1:
                indoc_weak_pairs.add((left_tok, right_tok))

        for col in mined_collocs:
            left_t = col.left_term
            right_t = col.right_term
            if (
                col.frequency >= 2
                and _PURE_CJK_RE.match(left_t)
                and _PURE_CJK_RE.match(right_t)
                and left_t not in _REAL_WORD_STOPWORDS
                and right_t not in _REAL_WORD_STOPWORDS
            ):
                indoc_colloc_left_to_rights[left_t].add(right_t)
                indoc_colloc_right_to_lefts[right_t].add(left_t)

        combined_scan_lengths = sorted(set(index.scan_lengths) | overlay_scan_lengths)
        return _InDocOverlay(
            doc_ngram_counts=dict(doc_ngram_counts),
            heading_terms=heading_terms,
            indoc_term_set=indoc_term_set,
            indoc_context_exact_pinyin=dict(indoc_context_exact_pinyin),
            indoc_context_fuzzy_pinyin=dict(indoc_context_fuzzy_pinyin),
            indoc_tier3_exact_pinyin=dict(indoc_tier3_exact_pinyin),
            indoc_tier3_fuzzy_pinyin=dict(indoc_tier3_fuzzy_pinyin),
            indoc_colloc_left_to_rights=dict(indoc_colloc_left_to_rights),
            indoc_colloc_right_to_lefts=dict(indoc_colloc_right_to_lefts),
            indoc_weak_pairs=indoc_weak_pairs,
            scan_lengths=combined_scan_lengths,
            has_matchers=bool(combined_scan_lengths),
            block_cjk_spans=block_cjk_spans,
        )

    def check(
        self,
        blocks: list[DocumentBlock],
        profile_id: str = "default",
        target_block_ids: set[str] | None = None,
    ) -> list[DraftIssue]:
        index = self._load_profile_index(profile_id)
        if not blocks:
            return []
        if target_block_ids is not None and not target_block_ids:
            return []

        freq_map = _get_jieba_freq()
        builtin_automaton = _get_builtin_automaton()
        overlay = self._build_indoc_overlay(blocks, index, freq_map=freq_map)

        all_issues: list[DraftIssue] = []
        last_heading_text = ""
        blocks_since_heading = 0

        for block in blocks:
            if not block.text or not block.text.strip():
                continue
            if _block_is_toc(block):
                continue

            if block.block_type == "heading":
                preceding_heading_text = ""
            else:
                blocks_since_heading += 1
                preceding_heading_text = (
                    last_heading_text
                    if blocks_since_heading <= _REAL_WORD_MAX_HEADING_DISTANCE
                    else ""
                )

            if target_block_ids is None or block.block_id in target_block_ids:
                block_issues = self._check_block(
                    block,
                    index,
                    freq_map,
                    builtin_automaton,
                    overlay=overlay,
                    preceding_heading_text=preceding_heading_text,
                )
                all_issues.extend(block_issues)

            if block.block_type == "heading":
                last_heading_text = block.text
                blocks_since_heading = 0

        return all_issues

    def _check_block(
        self,
        block: DocumentBlock,
        index: _LoadedProfileIndex,
        freq_map: dict[str, int],
        builtin_automaton: ahocorasick.Automaton,
        *,
        overlay: _InDocOverlay | None = None,
        preceding_heading_text: str = "",
    ) -> list[DraftIssue]:
        text = block.text

        # Protected spans (skip any candidate overlapping protected_spans)
        protected_merged = _merge_spans(
            [(ps.start, ps.end) for ps in block.protected_spans if ps.start < ps.end]
        )
        protected_starts = [s[0] for s in protected_merged]

        # Whitelist spans (Tier 0: suppresses ALL overlapping or equal matches)
        wl_hits = _scan_word_automaton(text, index.whitelist_automaton)
        whitelist_merged = _merge_spans([(s, e) for s, e, _ in wl_hits])
        whitelist_starts = [s[0] for s in whitelist_merged]

        # Exact active lexicon occurrences (for containment protection & collocation lookup)
        exact_lexicon_hits = _scan_word_automaton(text, index.exact_lexicon_automaton)

        # Sentence spans (for confused_concept context_keywords and collocations)
        sentences, sentence_starts = _split_sentence_spans(text)

        # Reuse pre-tokenized CJK spans from overlay when available to avoid double jieba runs.
        cached_spans = (
            overlay.block_cjk_spans.get(block.block_id) if overlay is not None else None
        )
        if cached_spans is not None:
            cjk_spans, cjk_span_starts = cached_spans
        else:
            cjk_spans, cjk_span_starts = _tokenize_block_cjk_spans(text, freq_map)

        def _is_suppressed(start: int, end: int) -> bool:
            return _overlaps_merged(
                start, end, whitelist_merged, whitelist_starts
            ) or _overlaps_merged(start, end, protected_merged, protected_starts)

        def _is_inside_exact_lexicon(start: int, end: int) -> bool:
            for e_start, e_end, e_term in exact_lexicon_hits:
                if e_term in index.exact_term_set and e_start <= start and end <= e_end:
                    return True
            return False

        candidates: list[_Candidate] = []

        # ------------------------------------------------------------------
        # Tiers 1 & 2: Domain and global confusion_rules (Aho-Corasick)
        # ------------------------------------------------------------------
        if index.confusion_automaton is not None:
            for end_idx, (wrong, rule_entries) in index.confusion_automaton.iter(text):
                start = end_idx - len(wrong) + 1
                end = end_idx + 1
                if not _is_ascii_boundary_valid(text, start, end):
                    continue
                if _is_suppressed(start, end):
                    continue

                sent_start, sent_end = _sentence_for_offset(
                    start, sentences, sentence_starts
                )
                sent_lower = text[sent_start:sent_end].lower()

                for tier, rule in rule_entries:
                    rule_kind: str = rule["rule_kind"]
                    canonical: str = rule["canonical_text"]
                    keywords: list[str] = rule["context_keywords"]
                    explanation: str = rule["explanation"]
                    rule_severity: Literal["error", "warning", "info"] = rule["severity"]

                    if keywords:
                        if not any(kw.lower() in sent_lower for kw in keywords):
                            continue

                    if rule_kind == "typo":
                        if not canonical or canonical == wrong:
                            continue
                        candidates.append(
                            _Candidate(
                                tier=tier,
                                start=start,
                                end=end,
                                original_text=wrong,
                                suggested_text=canonical,
                                category="typo",
                                severity=rule_severity,
                                reason=explanation or f"易错词规范：建议将“{wrong}”修改为“{canonical}”",
                                confidence=0.98 if tier == 1 else 0.96,
                                rule_code=(
                                    "domain_confusion_typo"
                                    if tier == 1
                                    else "global_confusion_typo"
                                ),
                                priority_score=(3, 1, 1 if tier == 1 else 0, 1, 0, 0),
                            )
                        )
                    elif rule_kind == "deprecated_term":
                        if canonical == wrong:
                            continue
                        candidates.append(
                            _Candidate(
                                tier=tier,
                                start=start,
                                end=end,
                                original_text=wrong,
                                suggested_text=canonical,
                                category="deprecated_term",
                                severity=rule_severity,
                                reason=explanation
                                or (
                                    f"已弃用术语，建议替换为“{canonical}”"
                                    if canonical
                                    else f"已弃用术语“{wrong}”，请核对规范表述"
                                ),
                                confidence=0.95 if tier == 1 else 0.93,
                                rule_code=(
                                    "domain_confusion_deprecated"
                                    if tier == 1
                                    else "global_confusion_deprecated"
                                ),
                                priority_score=(2, 1, 1 if tier == 1 else 0, 1, 0, 0),
                            )
                        )
                    elif rule_kind == "confused_concept":
                        suggested = "" if canonical == wrong else canonical
                        if keywords:
                            reason = explanation or (
                                f"易混概念提示：当前语境疑似混淆“{wrong}”与“{suggested}”"
                                if suggested
                                else f"易混概念提示：请核对“{wrong}”的上下文语义"
                            )
                            candidates.append(
                                _Candidate(
                                    tier=tier,
                                    start=start,
                                    end=end,
                                    original_text=wrong,
                                    suggested_text=suggested,
                                    category="confused_concept",
                                    severity=rule_severity,
                                    reason=reason,
                                    confidence=0.88 if tier == 1 else 0.86,
                                    rule_code=(
                                        "domain_confused_concept"
                                        if tier == 1
                                        else "global_confused_concept"
                                    ),
                                    priority_score=(2, 1, 1 if tier == 1 else 0, 1, 0, 0),
                                )
                            )
                        else:
                            reason = explanation or (
                                f"建议核对易混概念：“{wrong}”与“{suggested}”"
                                if suggested
                                else f"建议核对易混概念：“{wrong}”"
                            )
                            candidates.append(
                                _Candidate(
                                    tier=tier,
                                    start=start,
                                    end=end,
                                    original_text=wrong,
                                    suggested_text=suggested,
                                    category="confused_concept",
                                    severity="info",
                                    reason=reason,
                                    confidence=0.65 if tier == 1 else 0.62,
                                    rule_code=(
                                        "domain_confused_concept_advisory"
                                        if tier == 1
                                        else "global_confused_concept_advisory"
                                    ),
                                    priority_score=(1, 1, 1 if tier == 1 else 0, 0, 0, 0),
                                )
                            )

        # ------------------------------------------------------------------
        # Tier 3: Historical lexicon_terms + in-doc self-consistency overlay
        # ------------------------------------------------------------------
        has_tier3 = index.has_lexicon_matchers or (
            overlay is not None and overlay.has_matchers
        )
        if has_tier3:
            for cjk_info in cjk_spans:
                self._collect_lexicon_candidates(
                    cjk_info=cjk_info,
                    block_text=text,
                    preceding_heading_text=preceding_heading_text,
                    index=index,
                    overlay=overlay,
                    freq_map=freq_map,
                    sentences=sentences,
                    sentence_starts=sentence_starts,
                    exact_lexicon_hits=exact_lexicon_hits,
                    is_suppressed=_is_suppressed,
                    is_inside_exact_lexicon=_is_inside_exact_lexicon,
                    candidates=candidates,
                )

        # ------------------------------------------------------------------
        # Tier 4: BUILTIN_CONFUSIONS baseline (Aho-Corasick)
        # ------------------------------------------------------------------
        for end_idx, (wrong, canonical, explanation) in builtin_automaton.iter(text):
            start = end_idx - len(wrong) + 1
            end = end_idx + 1
            if _is_suppressed(start, end):
                continue
            if _is_inside_exact_lexicon(start, end):
                continue
            if len(wrong) in (2, 3) and self._builtin_crosses_dict_words(
                start, end, cjk_spans, cjk_span_starts
            ):
                continue

            candidates.append(
                _Candidate(
                    tier=4,
                    start=start,
                    end=end,
                    original_text=wrong,
                    suggested_text=canonical,
                    category="typo",
                    severity="error",
                    reason=explanation,
                    confidence=0.92,
                    rule_code="builtin_confusion",
                    priority_score=(1, 1, 0, 0, 0, 0),
                )
            )

        if not candidates:
            return []

        # Prefer pinpoint real-word homophone candidates (e.g. 屠夫->涂敷) over wider
        # in-doc-only wrapper compounds (e.g. 电极屠夫->电极涂敷) with identical minimal edit.
        rw_min_len_by_edit: dict[tuple[int, int, str, str], int] = {}
        for cand in candidates:
            if cand.tier == 3 and cand.rule_code == "lexicon_real_word_homophone":
                ce = _canonical_edit(cand.start, cand.end, cand.original_text, cand.suggested_text)
                span_len = cand.end - cand.start
                if ce not in rw_min_len_by_edit or span_len < rw_min_len_by_edit[ce]:
                    rw_min_len_by_edit[ce] = span_len
        if rw_min_len_by_edit:
            filtered_candidates: list[_Candidate] = []
            for cand in candidates:
                if (
                    cand.tier == 3
                    and cand.is_indoc_target
                    and cand.rule_code != "lexicon_real_word_homophone"
                ):
                    ce = _canonical_edit(
                        cand.start, cand.end, cand.original_text, cand.suggested_text
                    )
                    rw_len = rw_min_len_by_edit.get(ce)
                    if rw_len is not None and (cand.end - cand.start) > rw_len:
                        continue
                filtered_candidates.append(cand)
            candidates = filtered_candidates

        # ------------------------------------------------------------------
        # Strict conflict resolution:
        # tier asc -> span length desc -> priority_score desc -> start asc -> suggested_text asc
        # ------------------------------------------------------------------
        candidates.sort(
            key=lambda c: (
                c.tier,
                -(c.end - c.start),
                tuple(-x for x in c.priority_score),
                c.start,
                c.end,
                c.suggested_text,
            )
        )

        selected: list[_Candidate] = []
        accepted_spans: list[tuple[int, int]] = []
        for cand in candidates:
            if any(cand.start < a_end and a_start < cand.end for a_start, a_end in accepted_spans):
                continue
            selected.append(cand)
            accepted_spans.append((cand.start, cand.end))

        selected.sort(key=lambda c: (c.start, c.end))
        return [
            DraftIssue(
                block_id=block.block_id,
                start_offset=c.start,
                end_offset=c.end,
                original_text=c.original_text,
                suggested_text=c.suggested_text,
                category=c.category,
                severity=c.severity,
                source="lexicon",
                reason=c.reason,
                is_paragraph_level=False,
                confidence=c.confidence,
                rule_code=c.rule_code,
            )
            for c in selected
        ]

    @staticmethod
    def _builtin_crosses_dict_words(
        start: int,
        end: int,
        cjk_spans: list[_CjkSpanInfo],
        cjk_span_starts: list[int],
    ) -> bool:
        """Avoid flagging 2-char/3-char builtin typos that cut into intact dictionary words or
        straddle multi-char dictionary words (e.g. '按装置分类' -> '按装', '排放大气' -> '放大气',
        '反应推动' -> '反应推', '稳压气罐' -> '稳压气', '完整姓名' -> '完整姓').

        4+-char builtin typos are never exempted here so extended compounds like '配制文件系统'
        or '窜改数据库' are always detected.
        """
        return _builtin_crosses_dict_words(start, end, cjk_spans, cjk_span_starts)

    @staticmethod
    def _has_same_paragraph_echo(
        block_text: str,
        term: str,
        exclude_start: int,
        exclude_end: int,
    ) -> bool:
        pos = block_text.find(term)
        term_len = len(term)
        while pos != -1:
            end = pos + term_len
            if end <= exclude_start or pos >= exclude_end:
                return True
            pos = block_text.find(term, pos + 1)
        return False

    def _check_real_word_homophone(
        self,
        *,
        cand: str,
        i: int,
        j: int,
        k: int,
        cjk_info: _CjkSpanInfo,
        py_slice: tuple[str, ...],
        fpy_slice: tuple[str, ...],
        block_text: str,
        preceding_heading_text: str,
        index: _LoadedProfileIndex,
        overlay: _InDocOverlay | None,
        freq_map: dict[str, int],
        sentences: list[tuple[int, int]],
        sentence_starts: list[int],
        exact_lexicon_hits: list[tuple[int, int, str]],
        is_suppressed: Any,
        is_inside_exact_lexicon: Any,
        candidates: list[_Candidate],
        is_oov_two_char: bool = False,
    ) -> None:
        """Track B: strictly context-gated homophone detection for valid jieba words (k=2..4)
        and 2-char OOV typos (k=2, Review Focus #1)."""
        if overlay is None:
            return
        if is_oov_two_char:
            if k != 2:
                return
            if (
                cand[0] in _TRACK_B_OOV_EDGE_STOP_CHARS
                or cand[-1] in _TRACK_B_OOV_EDGE_STOP_CHARS
            ):
                return
        elif k not in (2, 3, 4):
            return
        if overlay.doc_ngram_counts.get(cand, 0) != 1:
            return
        if cand in _REAL_WORD_STOPWORDS:
            return

        span = cjk_info.span
        base = cjk_info.base
        span_len = len(span)
        tok_start = cjk_info.tok_start
        tok_end = cjk_info.tok_end
        tok_freq = cjk_info.tok_freq
        tok_id = cjk_info.tok_id

        # Token boundary integrity checks.
        if (
            tok_id[i] == tok_id[j - 1]
            and tok_freq[i] > 0
            and (tok_end[i] - tok_start[i]) > k
        ):
            return
        left_cut = tok_freq[i] if tok_start[i] < i else 0
        right_cut = tok_freq[j] if (j < span_len and tok_start[j] < j) else 0
        if is_oov_two_char:
            if left_cut > 0 or right_cut > 0:
                return
        else:
            if left_cut > 0 and right_cut > 0:
                return
            if k == 2 and (
                left_cut >= _REAL_WORD_BOUNDARY_CUT_THRESHOLD
                or right_cut >= _REAL_WORD_BOUNDARY_CUT_THRESHOLD
            ):
                return

        # Gate 2: Gather exact homophone targets (+ high-confidence fuzzy pinyin for k >= 3).
        # 2-char OOV candidates query only the in-doc context channel here (DB terms are handled
        # by the DB Tier 3 scan in _collect_lexicon_candidates).
        target_entries: dict[str, tuple[int, _LexiconEntry]] = {}
        exact_sources = (
            (overlay.indoc_context_exact_pinyin.get(py_slice),)
            if is_oov_two_char
            else (
                index.exact_pinyin_index.get(py_slice),
                overlay.indoc_context_exact_pinyin.get(py_slice),
            )
        )
        for hit_source in exact_sources:
            if not hit_source:
                continue
            for entry in hit_source:
                if entry.term == cand or entry.term in target_entries:
                    continue
                target_entries[entry.term] = (4, entry)

        if not is_oov_two_char and k >= 3:
            for hit_source in (
                index.fuzzy_pinyin_index.get(fpy_slice),
                overlay.indoc_context_fuzzy_pinyin.get(fpy_slice),
            ):
                if not hit_source:
                    continue
                for entry in hit_source:
                    if entry.term == cand or entry.term in target_entries:
                        continue
                    exact_syls = sum(
                        1 for a, b in zip(py_slice, entry.pinyin_tuple) if a == b
                    )
                    if exact_syls < k - 1:
                        continue
                    target_entries[entry.term] = (3, entry)

        if not target_entries:
            return

        abs_start = base + i
        abs_end = base + j
        if is_suppressed(abs_start, abs_end) or is_inside_exact_lexicon(abs_start, abs_end):
            return

        # Extract immediate left & right content tokens once for O(1) collocation checks.
        left_tok: str | None = None
        left_particle_tok: str | None = None
        if i > 0:
            lt = span[tok_start[i - 1] : i]
            if _is_content_zh_token(lt):
                left_tok = lt
            elif i >= 3 and span[i - 1] in _GRAMMATICAL_PARTICLES:
                ltp = span[tok_start[i - 2] : i - 1]
                if _is_content_zh_token(ltp):
                    left_particle_tok = ltp

        right_tok: str | None = None
        right_particle_tok: str | None = None
        if j < span_len:
            rt = span[j : tok_end[j]]
            if _is_content_zh_token(rt):
                right_tok = rt
            elif j + 2 < span_len and span[j] in _GRAMMATICAL_PARTICLES:
                rtp = span[j + 1 : tok_end[j + 1]]
                if _is_content_zh_token(rtp):
                    right_particle_tok = rtp

        sent_start, sent_end = _sentence_for_offset(abs_start, sentences, sentence_starts)
        cand_jfreq = 0 if is_oov_two_char else (freq_map.get(cand) or 0)

        for quality, entry in target_entries.values():
            target = entry.term
            if _is_legitimate_homophone_diff(cand, target):
                continue

            target_doc_freq = overlay.doc_ngram_counts.get(target, 0)
            is_strong_db = (not entry.is_indoc) and (
                entry.is_manual or entry.frequency >= 3 or entry.doc_frequency >= 2
            )
            if target_doc_freq < 2 and not is_strong_db:
                continue

            # Evidence (a): Collocation support (in-doc or historical DB)
            left_strong = False
            left_weak = False
            if left_tok is not None:
                if (
                    target in overlay.indoc_colloc_left_to_rights.get(left_tok, ())
                    or left_tok in index.colloc_right_to_lefts.get(target, ())
                    or (
                        len(left_tok) + len(target) <= 6
                        and (
                            overlay.doc_ngram_counts.get(left_tok + target, 0) >= 2
                            or (left_tok + target) in overlay.heading_terms
                        )
                    )
                ):
                    left_strong = True
                elif (left_tok, target) in overlay.indoc_weak_pairs:
                    left_weak = True
            elif left_particle_tok is not None and (
                target in overlay.indoc_colloc_left_to_rights.get(left_particle_tok, ())
                or left_particle_tok in index.colloc_right_to_lefts.get(target, ())
            ):
                left_strong = True

            right_strong = False
            right_weak = False
            if right_tok is not None:
                if (
                    right_tok in overlay.indoc_colloc_left_to_rights.get(target, ())
                    or right_tok in index.colloc_left_to_rights.get(target, ())
                    or (
                        len(target) + len(right_tok) <= 6
                        and (
                            overlay.doc_ngram_counts.get(target + right_tok, 0) >= 2
                            or (target + right_tok) in overlay.heading_terms
                        )
                    )
                ):
                    right_strong = True
                elif (target, right_tok) in overlay.indoc_weak_pairs:
                    right_weak = True
            elif right_particle_tok is not None and (
                right_particle_tok in overlay.indoc_colloc_left_to_rights.get(target, ())
                or right_particle_tok in index.colloc_left_to_rights.get(target, ())
            ):
                right_strong = True

            has_colloc = left_strong or right_strong or (left_weak and right_weak)

            if not has_colloc:
                expected_lefts = index.colloc_right_to_lefts.get(target)
                expected_rights = index.colloc_left_to_rights.get(target)
                if expected_lefts or expected_rights:
                    for e_start, e_end, e_term in exact_lexicon_hits:
                        if e_start < sent_start or e_end > sent_end:
                            continue
                        if expected_lefts and e_term in expected_lefts:
                            gap = abs_start - e_end
                            if 0 <= gap <= _REAL_WORD_DB_COLLOC_MAX_GAP:
                                has_colloc = True
                                break
                        if expected_rights and e_term in expected_rights:
                            gap = e_start - abs_end
                            if 0 <= gap <= _REAL_WORD_DB_COLLOC_MAX_GAP:
                                has_colloc = True
                                break

            # Evidence (b): Local echo in same paragraph or immediately preceding heading
            has_local_echo = self._has_same_paragraph_echo(
                block_text, target, abs_start, abs_end
            ) or (bool(preceding_heading_text) and target in preceding_heading_text)

            if not (has_colloc or has_local_echo):
                continue

            # Single-evidence (echo-only) safety guards for Track B:
            if not has_colloc:
                if is_oov_two_char:
                    # Do not slice a 2-char OOV out of a longer 3+ char OOV compound
                    # (e.g. 防化靴 -> 化靴 when 化学 happens to echo in the same paragraph).
                    if (
                        i > 0
                        and (tok_end[i - 1] - tok_start[i - 1] == 1)
                        and span[i - 1] not in _INDOC_COMPOSITION_PARTICLES
                    ):
                        continue
                    if (
                        j < span_len
                        and (tok_end[j] - tok_start[j] == 1)
                        and span[j] not in _INDOC_COMPOSITION_PARTICLES
                    ):
                        continue
                elif cand_jfreq >= _REAL_WORD_HIGH_FREQ_GUARD_THRESHOLD:
                    # Echo-only single evidence is disallowed for common jieba real words
                    # (freq >= 100); only allow when collocation supports it or cand is rare (< 100).
                    continue
                elif left_cut > 0 or right_cut > 0:
                    continue

            typo_label = "同音错别字" if is_oov_two_char else "同音真词错别字"
            if has_colloc and has_local_echo:
                confidence = 0.90
                reason = (
                    f"结合上下文高频搭配及本段/前序标题术语复现，疑似{typo_label}，"
                    f"建议修改为“{target}”"
                )
            elif has_colloc:
                confidence = 0.86
                reason = f"结合上下文高频搭配，疑似{typo_label}，建议修改为“{target}”"
            else:
                confidence = 0.86
                reason = f"结合本段或前序标题高频术语复现，疑似{typo_label}，建议修改为“{target}”"

            candidates.append(
                _Candidate(
                    tier=3,
                    start=abs_start,
                    end=abs_end,
                    original_text=cand,
                    suggested_text=target,
                    category="typo",
                    severity="warning",
                    reason=reason,
                    confidence=confidence,
                    rule_code="lexicon_real_word_homophone",
                    priority_score=entry.rank_tuple(quality),
                    is_indoc_target=entry.is_indoc,
                )
            )

    def _collect_lexicon_candidates(
        self,
        *,
        cjk_info: _CjkSpanInfo,
        block_text: str,
        preceding_heading_text: str,
        index: _LoadedProfileIndex,
        overlay: _InDocOverlay | None,
        freq_map: dict[str, int],
        sentences: list[tuple[int, int]],
        sentence_starts: list[int],
        exact_lexicon_hits: list[tuple[int, int, str]],
        is_suppressed: Any,
        is_inside_exact_lexicon: Any,
        candidates: list[_Candidate],
    ) -> None:
        span = cjk_info.span
        base = cjk_info.base
        span_len = len(span)
        tok_start = cjk_info.tok_start
        tok_end = cjk_info.tok_end
        tok_freq = cjk_info.tok_freq
        tok_id = cjk_info.tok_id

        py_tuple = tuple(_span_pinyin(span))
        fpy_tuple = normalize_fuzzy_pinyin(py_tuple)

        exact_pinyin_index = index.exact_pinyin_index
        fuzzy_pinyin_index = index.fuzzy_pinyin_index
        indoc_tier3_exact_pinyin = overlay.indoc_tier3_exact_pinyin if overlay is not None else {}
        indoc_tier3_fuzzy_pinyin = overlay.indoc_tier3_fuzzy_pinyin if overlay is not None else {}
        doc_ngram_counts = overlay.doc_ngram_counts if overlay is not None else {}
        heading_terms = overlay.heading_terms if overlay is not None else set()

        delete1_sub_by_len = index.delete1_sub_by_len
        delete1_del_by_len = index.delete1_del_by_len
        exact_cjk_by_len = index.exact_cjk_by_len
        transpose1_by_len = index.transpose1_by_len
        two_char_colloc_delete1 = index.two_char_colloc_delete1
        two_char_colloc_transpose = index.two_char_colloc_transpose
        exact_term_set = index.exact_term_set
        whitelist_set = index.whitelist_set
        scan_lengths = overlay.scan_lengths if overlay is not None else index.scan_lengths

        for k in scan_lengths:
            if k > span_len:
                break

            sub_map = delete1_sub_by_len.get(k) if k >= 3 else None
            trans_map = transpose1_by_len.get(k) if k >= 3 else None
            del_map = delete1_del_by_len.get(k) if k >= 4 else None
            ins_map = exact_cjk_by_len.get(k - 1) if k >= 4 else None
            check_two_colloc = k == 2 and bool(
                two_char_colloc_delete1 or two_char_colloc_transpose
            )

            for i in range(0, span_len - k + 1):
                j = i + k
                cand = span[i:j]

                # Skip exact known DB lexicon/whitelist terms unconditionally.
                if cand in exact_term_set or cand in whitelist_set:
                    continue

                # Valid jieba dictionary words take the strictly context-gated Track B channel.
                if (freq_map.get(cand) or 0) > 0:
                    if overlay is not None and k in (2, 3, 4):
                        self._check_real_word_homophone(
                            cand=cand,
                            i=i,
                            j=j,
                            k=k,
                            cjk_info=cjk_info,
                            py_slice=py_tuple[i:j],
                            fpy_slice=fpy_tuple[i:j],
                            block_text=block_text,
                            preceding_heading_text=preceding_heading_text,
                            index=index,
                            overlay=overlay,
                            freq_map=freq_map,
                            sentences=sentences,
                            sentence_starts=sentence_starts,
                            exact_lexicon_hits=exact_lexicon_hits,
                            is_suppressed=is_suppressed,
                            is_inside_exact_lexicon=is_inside_exact_lexicon,
                            candidates=candidates,
                            is_oov_two_char=False,
                        )
                    continue

                # Cheap O(1) dictionary-token boundary integrity checks.
                if (
                    tok_id[i] == tok_id[j - 1]
                    and tok_freq[i] > 0
                    and (tok_end[i] - tok_start[i]) > k
                ):
                    continue
                left_cut = tok_freq[i] if tok_start[i] < i else 0
                right_cut = tok_freq[j] if (j < span_len and tok_start[j] < j) else 0
                if left_cut > 0 and right_cut > 0:
                    continue
                if k in (2, 3) and (
                    left_cut >= _HIGH_FREQ_DICT_THRESHOLD
                    or right_cut >= _HIGH_FREQ_DICT_THRESHOLD
                ):
                    continue

                # Review Focus #1: 2-char OOV candidates with zero boundary cut also consult Track B
                # (context-gated in-doc channel) so typos like 电极涂夫工艺 -> 涂敷 are caught while
                # all 2-char in-doc terms stay excluded from context-free Tier 3 sliding windows.
                if k == 2 and overlay is not None and left_cut == 0 and right_cut == 0:
                    self._check_real_word_homophone(
                        cand=cand,
                        i=i,
                        j=j,
                        k=k,
                        cjk_info=cjk_info,
                        py_slice=py_tuple[i:j],
                        fpy_slice=fpy_tuple[i:j],
                        block_text=block_text,
                        preceding_heading_text=preceding_heading_text,
                        index=index,
                        overlay=overlay,
                        freq_map=freq_map,
                        sentences=sentences,
                        sentence_starts=sentence_starts,
                        exact_lexicon_hits=exact_lexicon_hits,
                        is_suppressed=is_suppressed,
                        is_inside_exact_lexicon=is_inside_exact_lexicon,
                        candidates=candidates,
                        is_oov_two_char=True,
                    )

                # Gather candidate lexicon matches for span[i:j] before doing heavier span checks.
                matched_entries: dict[
                    str, tuple[int, _LexiconEntry, str, str, float, Literal["error", "warning", "info"]]
                ] = {}

                cand_doc_freq = doc_ngram_counts.get(cand, 0)
                left_boundary_particle = (
                    tok_end[i] - tok_start[i] == 1 and span[i] in _GRAMMATICAL_PARTICLES
                )
                right_boundary_particle = (
                    tok_end[j - 1] - tok_start[j - 1] == 1 and span[j - 1] in _GRAMMATICAL_PARTICLES
                )
                # Track A scan-time guards #1 & #3: strict zero-cut and non-all-intact-word check.
                can_match_indoc_tier3 = (
                    overlay is not None
                    and k >= 3
                    and left_cut == 0
                    and right_cut == 0
                    and not _is_composed_of_intact_words_and_particles(i, j, cjk_info)
                )

                # 1) Exact homophone (k >= 2 for DB; k >= 3 zero-cut for Track A in-doc overlay)
                py_slice = py_tuple[i:j]
                for py_source in (
                    exact_pinyin_index.get(py_slice),
                    indoc_tier3_exact_pinyin.get(py_slice) if can_match_indoc_tier3 else None,
                ):
                    if not py_source:
                        continue
                    for entry in py_source:
                        if entry.term == cand or entry.term in matched_entries:
                            continue
                        if (left_boundary_particle and cand[0] != entry.term[0]) or (
                            right_boundary_particle and cand[-1] != entry.term[-1]
                        ):
                            continue
                        if _is_legitimate_homophone_diff(cand, entry.term):
                            continue
                        if entry.is_indoc:
                            if cand in heading_terms:
                                continue
                            entry_doc_freq = doc_ngram_counts.get(entry.term, 0)
                            if cand_doc_freq >= 2 and entry_doc_freq < 3 * cand_doc_freq:
                                continue
                            matched_entries[entry.term] = (
                                4,
                                entry,
                                "lexicon_indoc_homophone",
                                f"疑似同音错别字，本文档高频/标题规范术语为“{entry.term}”",
                                0.82,
                                "warning",
                            )
                        else:
                            sev: Literal["error", "warning", "info"] = (
                                "error" if (k >= 3 or entry.is_manual) else "warning"
                            )
                            conf = 0.92 if k >= 3 else 0.85
                            matched_entries[entry.term] = (
                                4,
                                entry,
                                "lexicon_homophone",
                                f"疑似同音错别字，词库标准术语为“{entry.term}”",
                                conf,
                                sev,
                            )

                # 2) Fuzzy pinyin (k >= 2 for DB; k >= 3 zero-cut for Track A in-doc overlay)
                fpy_slice = fpy_tuple[i:j]
                for fpy_source in (
                    fuzzy_pinyin_index.get(fpy_slice),
                    indoc_tier3_fuzzy_pinyin.get(fpy_slice) if can_match_indoc_tier3 else None,
                ):
                    if not fpy_source:
                        continue
                    for entry in fpy_source:
                        if entry.term == cand or entry.term in matched_entries:
                            continue
                        if (left_boundary_particle and cand[0] != entry.term[0]) or (
                            right_boundary_particle and cand[-1] != entry.term[-1]
                        ):
                            continue
                        if _is_legitimate_homophone_diff(cand, entry.term):
                            continue
                        if entry.is_indoc:
                            if cand in heading_terms:
                                continue
                            entry_doc_freq = doc_ngram_counts.get(entry.term, 0)
                            if cand_doc_freq >= 2 and entry_doc_freq < 3 * cand_doc_freq:
                                continue
                        exact_syls = sum(
                            1 for a, b in zip(py_slice, entry.pinyin_tuple) if a == b
                        )
                        if k == 2 and exact_syls < 1:
                            continue
                        if k >= 3 and exact_syls < (k - 1 if entry.is_indoc else k - 2):
                            continue
                        if entry.is_indoc:
                            matched_entries[entry.term] = (
                                3,
                                entry,
                                "lexicon_indoc_fuzzy_pinyin",
                                f"疑似近音/模糊音错别字，本文档高频术语为“{entry.term}”",
                                0.80,
                                "warning",
                            )
                        else:
                            conf = 0.84 if k >= 3 else 0.78
                            matched_entries[entry.term] = (
                                3,
                                entry,
                                "lexicon_fuzzy_pinyin",
                                f"疑似近音/模糊音错别字，词库标准术语为“{entry.term}”",
                                conf,
                                "warning",
                            )

                # 3) Adjacent transposition (k >= 3)
                if trans_map is not None:
                    t_hits = trans_map.get(cand)
                    if t_hits:
                        for entry in t_hits:
                            if entry.term == cand or entry.term in matched_entries:
                                continue
                            matched_entries[entry.term] = (
                                2,
                                entry,
                                "lexicon_edit_distance",
                                f"疑似相邻字倒置，词库标准术语为“{entry.term}”",
                                0.86,
                                "warning",
                            )

                # 4) Single-char substitution (k >= 3)
                if sub_map is not None:
                    for p in range(k):
                        key = cand[:p] + cand[p + 1 :]
                        s_hits = sub_map.get(key)
                        if not s_hits:
                            continue
                        diff_char = cand[p]
                        is_boundary = p == 0 or p == k - 1
                        if is_boundary and diff_char in _BOUNDARY_SUBSTITUTION_GUARD_CHARS:
                            continue
                        if k == 3 and is_boundary and diff_char in _LEN3_PRODUCTIVE_AFFIXES:
                            continue
                        if (
                            (tok_end[i + p] - tok_start[i + p]) >= 2
                            and tok_freq[i + p] >= 5
                        ):
                            continue
                        for term_p, entry in s_hits:
                            if term_p != p or entry.term == cand or entry.term in matched_entries:
                                continue
                            matched_entries[entry.term] = (
                                1,
                                entry,
                                "lexicon_edit_distance",
                                f"疑似形近/单字错别字，词库标准术语为“{entry.term}”",
                                0.82,
                                "warning",
                            )

                # 5) Interior missing-char deletion (k >= 4, term len = k + 1 >= 5)
                if (
                    del_map is not None
                    and left_cut == 0
                    and right_cut == 0
                    and cand[0] not in _GRAMMATICAL_PARTICLES
                    and cand[-1] not in _GRAMMATICAL_PARTICLES
                ):
                    d_hits = del_map.get(cand)
                    if d_hits:
                        for _, entry in d_hits:
                            if entry.term == cand or entry.term in matched_entries:
                                continue
                            matched_entries[entry.term] = (
                                1,
                                entry,
                                "lexicon_edit_distance",
                                f"疑似漏字，词库标准术语为“{entry.term}”",
                                0.82,
                                "warning",
                            )

                # 6) Interior extra-char insertion (k >= 4, term len = k - 1 >= 3)
                if ins_map is not None and left_cut == 0 and right_cut == 0:
                    for p in range(1, k - 1):
                        key = cand[:p] + cand[p + 1 :]
                        entry = ins_map.get(key)
                        if entry is None or entry.term == cand or entry.term in matched_entries:
                            continue
                        inserted = cand[p]
                        is_stutter = inserted == cand[p - 1] or inserted == cand[p + 1]
                        if not is_stutter:
                            if inserted in _INSERTION_MODIFIERS:
                                continue
                            if (
                                (tok_end[i + p] - tok_start[i + p]) >= 2
                                and tok_freq[i + p] >= 50
                            ):
                                continue
                        matched_entries[entry.term] = (
                            1,
                            entry,
                            "lexicon_edit_distance",
                            f"疑似多字/重字，词库标准术语为“{entry.term}”",
                            0.84 if is_stutter else 0.80,
                            "warning",
                        )

                # 7) 2-char collocation-supported edit-distance=1 (Review Focus #5)
                if check_two_colloc:
                    two_candidates: list[_LexiconEntry] = []
                    for entry in two_char_colloc_transpose.get(cand, ()):
                        if entry.term != cand and entry.term not in matched_entries:
                            two_candidates.append(entry)
                    if cand[0] not in _COLLOCATION_SUBSTITUTION_GUARD_CHARS:
                        for term_p, entry in two_char_colloc_delete1.get(cand[1], ()):
                            if term_p == 0 and entry.term != cand and entry.term not in matched_entries:
                                two_candidates.append(entry)
                    if cand[1] not in _COLLOCATION_SUBSTITUTION_GUARD_CHARS:
                        for term_p, entry in two_char_colloc_delete1.get(cand[0], ()):
                            if term_p == 1 and entry.term != cand and entry.term not in matched_entries:
                                two_candidates.append(entry)

                    if two_candidates:
                        abs_start = base + i
                        abs_end = base + j
                        for entry in two_candidates:
                            if entry.term in matched_entries:
                                continue
                            if self._has_collocation_support(
                                term=entry.term,
                                start=abs_start,
                                end=abs_end,
                                sentences=sentences,
                                sentence_starts=sentence_starts,
                                exact_lexicon_hits=exact_lexicon_hits,
                                colloc_left_to_rights=index.colloc_left_to_rights,
                                colloc_right_to_lefts=index.colloc_right_to_lefts,
                            ):
                                matched_entries[entry.term] = (
                                    2,
                                    entry,
                                    "lexicon_collocation_typo",
                                    f"结合历史高频搭配，疑似错别字，词库标准术语为“{entry.term}”",
                                    0.85,
                                    "warning",
                                )

                if not matched_entries:
                    continue

                abs_start = base + i
                abs_end = base + j
                if is_suppressed(abs_start, abs_end):
                    continue
                if is_inside_exact_lexicon(abs_start, abs_end):
                    continue

                for quality, entry, rule_code, reason, confidence, severity in matched_entries.values():
                    candidates.append(
                        _Candidate(
                            tier=3,
                            start=abs_start,
                            end=abs_end,
                            original_text=cand,
                            suggested_text=entry.term,
                            category="typo",
                            severity=severity,
                            reason=reason,
                            confidence=confidence,
                            rule_code=rule_code,
                            priority_score=entry.rank_tuple(quality),
                            is_indoc_target=entry.is_indoc,
                        )
                    )

    @staticmethod
    def _has_collocation_support(
        *,
        term: str,
        start: int,
        end: int,
        sentences: list[tuple[int, int]],
        sentence_starts: list[int],
        exact_lexicon_hits: list[tuple[int, int, str]],
        colloc_left_to_rights: dict[str, set[str]],
        colloc_right_to_lefts: dict[str, set[str]],
    ) -> bool:
        expected_lefts = colloc_right_to_lefts.get(term)
        expected_rights = colloc_left_to_rights.get(term)
        if not expected_lefts and not expected_rights:
            return False

        sent_start, sent_end = _sentence_for_offset(start, sentences, sentence_starts)
        for e_start, e_end, e_term in exact_lexicon_hits:
            if e_start < sent_start or e_end > sent_end:
                continue
            if expected_lefts and e_term in expected_lefts:
                gap = start - e_end
                if 0 <= gap <= _COLLOCATION_MAX_GAP:
                    return True
            if expected_rights and e_term in expected_rights:
                gap = e_start - end
                if 0 <= gap <= _COLLOCATION_MAX_GAP:
                    return True
        return False
