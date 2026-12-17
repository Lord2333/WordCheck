from __future__ import annotations

from bisect import bisect_right
from collections import defaultdict
from dataclasses import dataclass
import logging
import re
from typing import Any, Literal

import ahocorasick
import jieba
from pypinyin import Style, lazy_pinyin

from app.corpus.miner import compute_pinyin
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

_HIGH_FREQ_DICT_THRESHOLD = 200
_COLLOCATION_MAX_GAP = 12
_MAX_SCAN_TERM_LEN = 16

_BUILTIN_AUTOMATON: ahocorasick.Automaton | None = None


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


def _is_covered_by_merged(
    start: int,
    end: int,
    merged: list[tuple[int, int]],
    merged_starts: list[int],
) -> bool:
    if not merged:
        return False
    idx = bisect_right(merged_starts, start) - 1
    if idx < 0:
        return False
    m_start, m_end = merged[idx]
    return m_start <= start and end <= m_end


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


@dataclass(slots=True)
class _LexiconEntry:
    term: str
    pinyin_tuple: tuple[str, ...]
    fuzzy_tuple: tuple[str, ...]
    is_domain: bool
    is_manual: bool
    frequency: int
    doc_frequency: int

    def rank_tuple(self, match_quality: int) -> tuple[int, int, int, int, int]:
        return (
            match_quality,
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
    priority_score: tuple[int, int, int, int, int]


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

    def check(
        self,
        blocks: list[DocumentBlock],
        profile_id: str = "default",
    ) -> list[DraftIssue]:
        index = self._load_profile_index(profile_id)
        if not blocks:
            return []

        freq_map = _get_jieba_freq()
        builtin_automaton = _get_builtin_automaton()

        all_issues: list[DraftIssue] = []
        for block in blocks:
            if not block.text or not block.text.strip():
                continue
            block_issues = self._check_block(block, index, freq_map, builtin_automaton)
            all_issues.extend(block_issues)
        return all_issues

    def _check_block(
        self,
        block: DocumentBlock,
        index: _LoadedProfileIndex,
        freq_map: dict[str, int],
        builtin_automaton: ahocorasick.Automaton,
    ) -> list[DraftIssue]:
        text = block.text

        # Protected spans (skip any candidate completely covered by protected_spans)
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

        # Tokenize CJK spans once with HMM=False for O(1) dictionary boundary integrity checks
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
            tid = 0
            for tok in jieba.cut(span, HMM=False):
                end_pos = pos + len(tok)
                t_freq = (freq_map.get(tok) or 0) if len(tok) >= 2 else 0
                for idx in range(pos, end_pos):
                    tok_start[idx] = pos
                    tok_end[idx] = end_pos
                    tok_freq[idx] = t_freq
                    tok_id[idx] = tid
                pos = end_pos
                tid += 1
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

        def _is_suppressed(start: int, end: int) -> bool:
            if _overlaps_merged(start, end, whitelist_merged, whitelist_starts):
                return True
            if _is_covered_by_merged(start, end, protected_merged, protected_starts):
                return True
            return False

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
                                priority_score=(3, 1 if tier == 1 else 0, 1, 0, 0),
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
                                priority_score=(2, 1 if tier == 1 else 0, 1, 0, 0),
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
                                    priority_score=(2, 1 if tier == 1 else 0, 1, 0, 0),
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
                                    priority_score=(1, 1 if tier == 1 else 0, 0, 0, 0),
                                )
                            )

        # ------------------------------------------------------------------
        # Tier 3: Historical lexicon_terms (homophone / fuzzy pinyin / edit-dist=1)
        # ------------------------------------------------------------------
        if index.has_lexicon_matchers:
            for cjk_info in cjk_spans:
                self._collect_lexicon_candidates(
                    cjk_info=cjk_info,
                    index=index,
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
            if len(wrong) == 2 and self._builtin_two_char_crosses_dict_words(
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
                    priority_score=(1, 0, 0, 0, 0),
                )
            )

        if not candidates:
            return []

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
    def _builtin_two_char_crosses_dict_words(
        start: int,
        end: int,
        cjk_spans: list[_CjkSpanInfo],
        cjk_span_starts: list[int],
    ) -> bool:
        """Avoid flagging 2-char builtin typos that cut into high-frequency dictionary words
        or straddle two intact dictionary words (e.g. '按装置分类' -> '按装', '既使用缓存' -> '既使',
        '各组健康' -> '组健', '该部暑期停机' -> '部暑', '支架够高' -> '架够', '一并法律' -> '并法')."""
        if not cjk_spans:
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
        return (
            (left_cut > 0 and right_cut > 0)
            or left_cut >= _HIGH_FREQ_DICT_THRESHOLD
            or right_cut >= _HIGH_FREQ_DICT_THRESHOLD
        )

    def _collect_lexicon_candidates(
        self,
        *,
        cjk_info: _CjkSpanInfo,
        index: _LoadedProfileIndex,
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
        delete1_sub_by_len = index.delete1_sub_by_len
        delete1_del_by_len = index.delete1_del_by_len
        exact_cjk_by_len = index.exact_cjk_by_len
        transpose1_by_len = index.transpose1_by_len
        two_char_colloc_delete1 = index.two_char_colloc_delete1
        two_char_colloc_transpose = index.two_char_colloc_transpose
        exact_term_set = index.exact_term_set
        whitelist_set = index.whitelist_set

        for k in index.scan_lengths:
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

                # Skip exact known lexicon/whitelist terms and valid jieba dictionary words.
                if cand in exact_term_set or cand in whitelist_set:
                    continue
                if (freq_map.get(cand) or 0) > 0:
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
                if k == 2 and (
                    left_cut >= _HIGH_FREQ_DICT_THRESHOLD
                    or right_cut >= _HIGH_FREQ_DICT_THRESHOLD
                ):
                    continue

                # Gather candidate lexicon matches for span[i:j] before doing heavier span checks.
                matched_entries: dict[
                    str, tuple[int, _LexiconEntry, str, str, float, Literal["error", "warning", "info"]]
                ] = {}

                # 1) Exact homophone (k >= 2)
                py_slice = py_tuple[i:j]
                py_hits = exact_pinyin_index.get(py_slice)
                if py_hits:
                    for entry in py_hits:
                        if entry.term == cand:
                            continue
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

                # 2) Fuzzy pinyin (k >= 2)
                fpy_slice = fpy_tuple[i:j]
                fpy_hits = fuzzy_pinyin_index.get(fpy_slice)
                if fpy_hits:
                    for entry in fpy_hits:
                        if entry.term == cand or entry.term in matched_entries:
                            continue
                        exact_syls = sum(
                            1 for a, b in zip(py_slice, entry.pinyin_tuple) if a == b
                        )
                        if k == 2 and exact_syls < 1:
                            continue
                        if k >= 3 and exact_syls < k - 2:
                            continue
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
