from __future__ import annotations

import logging
import math
import re
import threading
from bisect import bisect_right
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Any, Protocol

import ahocorasick
from pypinyin import Style, pinyin

from app.config import RuntimeConfig
from app.engine.lexicon_checker import (
    extract_indoc_high_freq_terms,
    normalize_fuzzy_syllable,
)
from app.engine.standard_prefixes import STANDARD_CODE_PREFIX_REGEX_ALT
from app.models.schemas import DocumentBlock, DraftIssue

logger = logging.getLogger(__name__)

CSC_RULE_CODE = "offline_csc_homophone"
CSC_STANDALONE_CONFIDENCE = 0.82
DEFAULT_CSC_BATCH_SIZE = 8
DEFAULT_CSC_MAX_SEQ_LEN = 256
_FLOAT_EPSILON = 1e-9

_HAS_CJK_RE = re.compile(r"[\u4e00-\u9fff]")
_SENTENCE_SPLIT_RE = re.compile(r"[^。！？!?\n]+[。！？!?\n]*")
_SECONDARY_SPLIT_RE = re.compile(r"[^；;，,、]+[；;，,、]*")

# Inline code, URLs, emails, Windows paths, and technical standard identifiers shielded from edits.
_INLINE_CODE_RE = re.compile(r"`[^`\n]+`")
_URL_RE = re.compile(
    r"(?:https?|ftp)://[^\s\u4e00-\u9fff（）()【】《》，。；、\"'<>]+"
    r"|(?<![A-Za-z0-9_])www\.[^\s\u4e00-\u9fff（）()【】《》，。；、\"'<>]+"
)
_EMAIL_RE = re.compile(
    r"(?<![A-Za-z0-9._%+-])[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}(?![A-Za-z0-9.-])"
)
_WIN_PATH_RE = re.compile(r"(?<![A-Za-z0-9_])[A-Za-z]:\\[^\s\u4e00-\u9fff]+")

_STANDARD_CODE_RE = re.compile(
    r"(?:(?:国家标准|行业标准|企业标准|国军标|国标|行标|企标)\s*)?"
    r"(?<![A-Za-z0-9])"
    r"(?:"
    rf"(?:{STANDARD_CODE_PREFIX_REGEX_ALT})"
    r"\s*[A-Za-z0-9]+(?:[.\-/—–−:][A-Za-z0-9]+)*"
    r"|Q/[\u4e00-\u9fffA-Za-z0-9_]+(?:[\s.\-/—–−]*[A-Za-z0-9]+)+"
    r")"
    r"(?:\s*第[0-9一二三四五六七八九十]+部分)?"
    r"(?:\s*[（(](?:试行|暂行|代替[^)）\n]{1,24}|第[0-9一二三四五六七八九十]+部分|[甲乙丙丁ABCD])[)）])?"
    r"(?:\s*《[^》\n]{1,80}》)?"
)

# Curated high-confidence Chinese visually confusable character groups (形近字集).
# Kept strictly to genuine structural lookalikes so synonym/semantic rewrites are never passed.
_VISUAL_CONFUSION_GROUPS: tuple[str, ...] = (
    "已己巳",
    "末未",
    "辨辩瓣辫",
    "拆折析",
    "拔拨",
    "徒徙陡",
    "即既",
    "密蜜",
    "候侯",
    "治冶",
    "采彩踩",
    "具俱",
    "竞竟",
    "壁璧",
    "幅副",
    "博搏",
    "厉励",
    "销消",
    "详祥",
    "燥躁",
    "戊戌戍戎",
    "崇祟",
    "赢羸",
    "刺剌",
    "盲肓",
    "茶荼",
    "尝赏",
    "毫豪",
    "券卷",
    "段锻",
    "核孩",
    "账帐",
    "籍藉",
    "蓝篮",
    "署暑",
    "概慨",
    "模摸",
    "型形",
    "稳隐",
    "径经",
    "载裁截",
    "准淮",
    "待侍",
    "供洪",
    "修循",
    "延廷",
    "彻砌",
    "撤澈",
    "检捡",
    "测侧",
    "效校",
    "编偏",
    "熔溶",
    "碳炭",
    "阈阀",
    "拟似",
    "阻组",
)


def _build_visual_confusion_map(groups: tuple[str, ...]) -> dict[str, frozenset[str]]:
    acc: dict[str, set[str]] = {}
    for group in groups:
        chars = set(group)
        for ch in chars:
            acc.setdefault(ch, set()).update(chars - {ch})
    return {ch: frozenset(peers) for ch, peers in acc.items()}


_VISUAL_CONFUSION_MAP: dict[str, frozenset[str]] = _build_visual_confusion_map(
    _VISUAL_CONFUSION_GROUPS
)


class _CancelEventProtocol(Protocol):
    def is_set(self) -> bool: ...


@dataclass(frozen=True, slots=True)
class CscTokenPrediction:
    """Character-level replacement prediction emitted by a CSC model runner."""

    char_index: int
    orig_char: str
    pred_char: str
    pred_prob: float
    orig_prob: float


CscRawPrediction = CscTokenPrediction | tuple[int, str, str, float, float]
CscRunner = Callable[[list[str]], Sequence[Sequence[CscRawPrediction]]]


@dataclass(frozen=True, slots=True)
class _TextSegment:
    block_order: int
    block_id: str
    start_offset: int
    text: str


@dataclass(frozen=True, slots=True)
class _AcceptedCharEdit:
    offset: int
    orig_char: str
    pred_char: str
    pred_prob: float
    orig_prob: float
    match_kind: str


def _is_cjk_char(ch: str) -> bool:
    return len(ch) == 1 and "\u4e00" <= ch <= "\u9fff"


@lru_cache(maxsize=8192)
def _char_pinyin_sets(ch: str) -> tuple[frozenset[str], frozenset[str]]:
    """Return ``(exact_syllables, fuzzy_syllables)`` for a single CJK ideograph.

    Uses up to the top 3 modern Mandarin readings from ``pypinyin`` (handling common
    polyphones such as 长/行/重/调/参 without admitting archaic outliers) and reuses
    ``normalize_fuzzy_syllable`` from ``lexicon_checker``.
    """
    raw_matrix = pinyin(ch, style=Style.NORMAL, heteronym=True)
    readings = raw_matrix[0][:3] if raw_matrix and raw_matrix[0] else []
    exact = frozenset(s.strip().lower() for s in readings if s and s.strip())
    fuzzy = frozenset(normalize_fuzzy_syllable(s) for s in exact if s)
    return exact, fuzzy


def is_phonetic_or_visual_confusable(orig_char: str, pred_char: str) -> tuple[bool, str]:
    """Gate 2: Allow replacement iff chars are homophones, fuzzy homophones, or visual lookalikes."""
    if not _is_cjk_char(orig_char) or not _is_cjk_char(pred_char) or orig_char == pred_char:
        return False, ""

    orig_exact, orig_fuzzy = _char_pinyin_sets(orig_char)
    pred_exact, pred_fuzzy = _char_pinyin_sets(pred_char)

    if orig_exact and pred_exact and (orig_exact & pred_exact):
        return True, "同音"
    if orig_fuzzy and pred_fuzzy and (orig_fuzzy & pred_fuzzy):
        return True, "近音/模糊音"
    if pred_char in _VISUAL_CONFUSION_MAP.get(orig_char, ()):
        return True, "形近字"
    return False, ""


def _check_onnx_deps_available() -> bool:
    """Lazy-check whether optional CSC runtime dependencies are importable."""
    try:
        import numpy  # noqa: F401
        import onnxruntime  # noqa: F401
        import tokenizers  # noqa: F401
    except ImportError:
        return False
    return True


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


def _build_term_automaton(terms: set[str]) -> ahocorasick.Automaton | None:
    if not terms:
        return None
    auto = ahocorasick.Automaton()
    for term in terms:
        if term:
            auto.add_word(term, len(term))
    if len(auto) == 0:
        return None
    auto.make_automaton()
    return auto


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


def _compute_shielded_spans(
    block: DocumentBlock,
    term_automaton: ahocorasick.Automaton | None,
) -> tuple[list[tuple[int, int]], list[int]]:
    """Gate 3: Compute merged character spans shielded from CSC modification in one block."""
    text = block.text
    text_len = len(text)
    raw_spans: list[tuple[int, int]] = []

    for prot in block.protected_spans:
        start = max(0, min(text_len, int(prot.start)))
        end = max(0, min(text_len, int(prot.end)))
        if start < end:
            raw_spans.append((start, end))

    if term_automaton is not None and text:
        for end_idx, length in term_automaton.iter(text):
            start = end_idx - length + 1
            end = end_idx + 1
            if _is_ascii_boundary_valid(text, start, end):
                raw_spans.append((start, end))

    for regex in (_STANDARD_CODE_RE, _INLINE_CODE_RE, _URL_RE, _EMAIL_RE, _WIN_PATH_RE):
        for match in regex.finditer(text):
            if match.start() < match.end():
                raw_spans.append((match.start(), match.end()))

    merged = _merge_spans(raw_spans)
    return merged, [s[0] for s in merged]


def _append_trimmed_segment(
    out: list[tuple[int, str]],
    text: str,
    raw_start: int,
    raw_end: int,
) -> None:
    seg = text[raw_start:raw_end]
    lead_strip = len(seg) - len(seg.lstrip())
    trimmed = seg.strip()
    if not trimmed or not _HAS_CJK_RE.search(trimmed):
        return
    start = raw_start + lead_strip
    out.append((start, trimmed))


def _split_block_segments(text: str, max_chars: int) -> list[tuple[int, str]]:
    """Split block text into CJK-bearing sentence chunks preserving exact character offsets."""
    if not text or not _HAS_CJK_RE.search(text):
        return []

    limit = max(16, int(max_chars))
    segments: list[tuple[int, str]] = []

    for sent_match in _SENTENCE_SPLIT_RE.finditer(text):
        s_start = sent_match.start()
        s_end = sent_match.end()
        if s_end - s_start <= limit:
            _append_trimmed_segment(segments, text, s_start, s_end)
            continue

        # Long sentence: sub-split on secondary punctuation, packing chunks up to `limit`.
        chunk_start = s_start
        chunk_end = s_start
        for sub_match in _SECONDARY_SPLIT_RE.finditer(text, s_start, s_end):
            sub_start = sub_match.start()
            sub_end = sub_match.end()
            if chunk_end > chunk_start and (sub_end - chunk_start) > limit:
                _append_trimmed_segment(segments, text, chunk_start, chunk_end)
                chunk_start = sub_start
            if (sub_end - sub_start) > limit:
                # Clause itself exceeds limit: emit fixed windows.
                if chunk_end > chunk_start:
                    _append_trimmed_segment(segments, text, chunk_start, chunk_end)
                pos = sub_start
                while pos < sub_end:
                    win_end = min(pos + limit, sub_end)
                    _append_trimmed_segment(segments, text, pos, win_end)
                    pos = win_end
                chunk_start = sub_end
                chunk_end = sub_end
            else:
                chunk_end = sub_end
        if chunk_end > chunk_start:
            _append_trimmed_segment(segments, text, chunk_start, chunk_end)

    return segments


def _normalize_prediction(raw: CscRawPrediction) -> CscTokenPrediction | None:
    if isinstance(raw, CscTokenPrediction):
        return raw
    if isinstance(raw, tuple) and len(raw) == 5:
        idx, orig_ch, pred_ch, pred_prob, orig_prob = raw
        return CscTokenPrediction(
            char_index=int(idx),
            orig_char=str(orig_ch),
            pred_char=str(pred_ch),
            pred_prob=float(pred_prob),
            orig_prob=float(orig_prob),
        )
    return None


class _OnnxMacBertBackend:
    """Pure-local CPU ONNX Runtime inference backend for HuggingFace MacBERT4CSC exports."""

    def __init__(self, model_dir: Path, *, max_seq_len: int = DEFAULT_CSC_MAX_SEQ_LEN) -> None:
        import numpy as np
        import onnxruntime as ort
        import tokenizers

        self._np = np
        self._max_seq_len = max(16, int(max_seq_len))

        model_path = model_dir / "model.onnx"
        tokenizer_json = model_dir / "tokenizer.json"
        vocab_txt = model_dir / "vocab.txt"

        if tokenizer_json.is_file() and tokenizer_json.stat().st_size > 0:
            self._tokenizer = tokenizers.Tokenizer.from_file(str(tokenizer_json))
        elif vocab_txt.is_file() and vocab_txt.stat().st_size > 0:
            self._tokenizer = tokenizers.BertWordPieceTokenizer(
                str(vocab_txt),
                lowercase=True,
            )
        else:
            raise FileNotFoundError(
                f"Neither tokenizer.json nor vocab.txt found in {model_dir}"
            )

        sess_options = ort.SessionOptions()
        sess_options.graph_optimization_level = ort.GraphOptimizationLevel.ORT_ENABLE_ALL
        self._session = ort.InferenceSession(
            str(model_path),
            sess_options=sess_options,
            providers=["CPUExecutionProvider"],
        )
        self._input_names: frozenset[str] = frozenset(
            inp.name for inp in self._session.get_inputs()
        )
        pad_id = self._tokenizer.token_to_id("[PAD]")
        unk_id = self._tokenizer.token_to_id("[UNK]")
        self._pad_id: int = int(pad_id) if pad_id is not None else 0
        self._unk_id: int | None = int(unk_id) if unk_id is not None else None

    def __call__(self, segments: list[str]) -> list[list[CscTokenPrediction]]:
        if not segments:
            return []

        np = self._np
        encodings = [self._tokenizer.encode(seg, add_special_tokens=True) for seg in segments]

        truncated_ids: list[list[int]] = []
        truncated_masks: list[list[int]] = []
        truncated_types: list[list[int]] = []
        truncated_offsets: list[list[tuple[int, int]]] = []

        max_len = 0
        for enc in encodings:
            ids = list(enc.ids[: self._max_seq_len])
            mask = list(enc.attention_mask[: self._max_seq_len])
            type_ids = list(getattr(enc, "type_ids", [0] * len(ids))[: self._max_seq_len])
            offsets = list(enc.offsets[: self._max_seq_len])
            max_len = max(max_len, len(ids))
            truncated_ids.append(ids)
            truncated_masks.append(mask)
            truncated_types.append(type_ids)
            truncated_offsets.append(offsets)

        if max_len == 0:
            return [[] for _ in segments]

        batch_size = len(segments)
        input_ids = np.full((batch_size, max_len), self._pad_id, dtype=np.int64)
        attention_mask = np.zeros((batch_size, max_len), dtype=np.int64)
        token_type_ids = np.zeros((batch_size, max_len), dtype=np.int64)

        for row_idx in range(batch_size):
            seq_len = len(truncated_ids[row_idx])
            input_ids[row_idx, :seq_len] = truncated_ids[row_idx]
            attention_mask[row_idx, :seq_len] = truncated_masks[row_idx]
            token_type_ids[row_idx, :seq_len] = truncated_types[row_idx]

        feed: dict[str, Any] = {}
        if "input_ids" in self._input_names:
            feed["input_ids"] = input_ids
        if "attention_mask" in self._input_names:
            feed["attention_mask"] = attention_mask
        if "token_type_ids" in self._input_names:
            feed["token_type_ids"] = token_type_ids

        outputs = self._session.run(None, feed)
        logits = np.asarray(outputs[0], dtype=np.float32)
        if logits.ndim != 3:
            raise ValueError(f"Expected 3D logits tensor from CSC ONNX model, got shape {logits.shape}")

        results: list[list[CscTokenPrediction]] = []
        vocab_size = logits.shape[2]

        for row_idx, seg in enumerate(segments):
            seg_preds: list[CscTokenPrediction] = []
            ids = truncated_ids[row_idx]
            offsets = truncated_offsets[row_idx]

            for pos_idx, (orig_id, (char_start, char_end)) in enumerate(
                zip(ids, offsets, strict=True)
            ):
                # Skip special tokens ([CLS], [SEP], [PAD]) and non-unit token spans.
                if char_start == char_end or (char_end - char_start) != 1:
                    continue
                if char_start < 0 or char_start >= len(seg):
                    continue
                orig_char = seg[char_start]
                if not _is_cjk_char(orig_char):
                    continue
                # Never attempt to rewrite OOV/[UNK] characters where the model lacks a valid token.
                if self._unk_id is not None and orig_id == self._unk_id:
                    continue
                if orig_id < 0 or orig_id >= vocab_size:
                    continue
                orig_tok = self._tokenizer.id_to_token(orig_id)
                if orig_tok != orig_char:
                    continue

                row_logits = logits[row_idx, pos_idx]
                shifted = row_logits - float(np.max(row_logits))
                exp_vals = np.exp(shifted)
                denom = float(np.sum(exp_vals))
                if denom <= 0.0 or not math.isfinite(denom):
                    continue

                pred_id = int(np.argmax(exp_vals))
                if pred_id == orig_id:
                    continue
                pred_token = self._tokenizer.id_to_token(pred_id)
                if not pred_token or not _is_cjk_char(pred_token) or pred_token == orig_char:
                    continue

                pred_prob = float(exp_vals[pred_id]) / denom
                orig_prob = float(exp_vals[orig_id]) / denom
                seg_preds.append(
                    CscTokenPrediction(
                        char_index=char_start,
                        orig_char=orig_char,
                        pred_char=pred_token,
                        pred_prob=pred_prob,
                        orig_prob=orig_prob,
                    )
                )

            results.append(seg_preds)

        return results


class CscChecker:
    """Layer 1.5 pluggable offline ONNX MacBERT4CSC Chinese spelling correction engine.

    Enforces four precision guards (probability+margin, phonetic/visual confusion,
    terminology/whitelist/standard/protected/TOC shielding, and confidence tiering)
    and never performs any network request or automatic model download.
    """

    def __init__(
        self,
        config: RuntimeConfig,
        *,
        runner: CscRunner | None = None,
        batch_size: int = DEFAULT_CSC_BATCH_SIZE,
        max_seq_len: int = DEFAULT_CSC_MAX_SEQ_LEN,
    ) -> None:
        self.config = config
        self._custom_runner = runner
        self._batch_size = max(1, int(batch_size))
        self._max_seq_len = max(16, int(max_seq_len))
        self._model_dir: Path = config.resolved_csc_model_dir
        self._onnx_backend: _OnnxMacBertBackend | None = None
        self._load_failed: bool = False
        self._load_lock = threading.Lock()

    @property
    def model_dir(self) -> Path:
        return self._model_dir

    def _has_local_model_files(self) -> bool:
        if not self._model_dir.is_dir():
            return False
        model_file = self._model_dir / "model.onnx"
        if not (model_file.is_file() and model_file.stat().st_size > 0):
            return False
        tokenizer_json = self._model_dir / "tokenizer.json"
        vocab_txt = self._model_dir / "vocab.txt"
        has_tokenizer = (
            (tokenizer_json.is_file() and tokenizer_json.stat().st_size > 0)
            or (vocab_txt.is_file() and vocab_txt.stat().st_size > 0)
        )
        return has_tokenizer

    @property
    def model_ready(self) -> bool:
        """True iff a custom runner is injected OR valid local ONNX artifacts + runtime deps exist."""
        if self._load_failed:
            return False
        if self._custom_runner is not None:
            return True
        if self._onnx_backend is not None:
            return True
        return self._has_local_model_files() and _check_onnx_deps_available()

    def is_ready(self) -> bool:
        """True iff CSC is enabled in config AND local inference backend is ready."""
        return bool(self.config.csc_enabled) and self.model_ready

    def _get_or_load_runner(self) -> CscRunner | None:
        if self._custom_runner is not None:
            return self._custom_runner
        if self._onnx_backend is not None:
            return self._onnx_backend
        if self._load_failed:
            return None

        with self._load_lock:
            if self._onnx_backend is not None:
                return self._onnx_backend
            if self._load_failed:
                return None
            if not (self._has_local_model_files() and _check_onnx_deps_available()):
                return None
            try:
                self._onnx_backend = _OnnxMacBertBackend(
                    self._model_dir,
                    max_seq_len=self._max_seq_len,
                )
            except Exception as exc:  # noqa: BLE001
                logger.warning(
                    "Failed to load local MacBERT4CSC ONNX model from %s: %s",
                    self._model_dir,
                    exc,
                )
                self._load_failed = True
                return None
            return self._onnx_backend

    def check(
        self,
        blocks: list[DocumentBlock],
        *,
        whitelist_terms: Iterable[str] = (),
        protected_terms: Iterable[str] = (),
        target_block_ids: set[str] | None = None,
        cancel_event: _CancelEventProtocol | None = None,
        on_progress: Callable[[int, int], None] | None = None,
    ) -> list[DraftIssue]:
        """Run offline Layer 1.5 CSC homophone check across document blocks."""
        if not self.is_ready() or not blocks:
            return []
        if target_block_ids is not None and not target_block_ids:
            return []
        if cancel_event is not None and cancel_event.is_set():
            return []

        runner = self._get_or_load_runner()
        if runner is None:
            return []

        # Build Gate 3 terminology & whitelist shield (including auto-extracted in-doc freq >= 2 terms).
        shield_terms: set[str] = set()
        for term in whitelist_terms:
            cleaned = (term or "").strip()
            if cleaned:
                shield_terms.add(cleaned)
        for term in protected_terms:
            cleaned = (term or "").strip()
            if len(cleaned) >= 2:
                shield_terms.add(cleaned)
        indoc_terms = extract_indoc_high_freq_terms(blocks, min_freq=2)
        for term in indoc_terms:
            if len(term) >= 2:
                shield_terms.add(term)

        term_automaton = _build_term_automaton(shield_terms)

        block_by_id: dict[str, DocumentBlock] = {}
        block_order_map: dict[str, int] = {}
        shielded_by_block: dict[str, tuple[list[tuple[int, int]], list[int]]] = {}
        segments: list[_TextSegment] = []
        max_chunk_chars = min(180, max(16, self._max_seq_len - 2))

        for idx, block in enumerate(blocks):
            if target_block_ids is not None and block.block_id not in target_block_ids:
                continue
            if not block.text or not block.text.strip():
                continue
            if bool((block.source_meta or {}).get("is_toc")):
                continue
            block_by_id[block.block_id] = block
            block_order_map[block.block_id] = idx
            block_segments = _split_block_segments(block.text, max_chunk_chars)
            if not block_segments:
                continue
            shielded_by_block[block.block_id] = _compute_shielded_spans(block, term_automaton)
            for seg_start, seg_text in block_segments:
                segments.append(
                    _TextSegment(
                        block_order=idx,
                        block_id=block.block_id,
                        start_offset=seg_start,
                        text=seg_text,
                    )
                )

        if not segments:
            return []

        total_segments = len(segments)
        completed_segments = 0
        min_prob = self.config.csc_min_prob
        min_margin = self.config.csc_min_margin

        # Accepted per-character edits keyed by block_id -> offset -> best _AcceptedCharEdit
        accepted_by_block: dict[str, dict[int, _AcceptedCharEdit]] = {}

        for batch_start in range(0, total_segments, self._batch_size):
            if cancel_event is not None and cancel_event.is_set():
                break

            batch = segments[batch_start : batch_start + self._batch_size]
            batch_texts = [seg.text for seg in batch]

            try:
                batch_outputs = runner(batch_texts)
            except Exception as exc:  # noqa: BLE001
                logger.warning("Local MacBERT4CSC inference failed cleanly: %s", exc)
                break

            if len(batch_outputs) != len(batch):
                logger.warning(
                    "CSC runner returned %d prediction lists for %d segments; skipping batch.",
                    len(batch_outputs),
                    len(batch),
                )
                completed_segments += len(batch)
                if on_progress is not None:
                    on_progress(completed_segments, total_segments)
                continue

            for seg, raw_preds in zip(batch, batch_outputs, strict=True):
                block = block_by_id[seg.block_id]
                shielded_spans, shielded_starts = shielded_by_block[seg.block_id]
                block_edits = accepted_by_block.setdefault(seg.block_id, {})

                for raw_pred in raw_preds:
                    pred = _normalize_prediction(raw_pred)
                    if pred is None:
                        continue

                    # Gate 1: Bounds, CJK-only, exact character match, probability & margin.
                    if pred.char_index < 0 or pred.char_index >= len(seg.text):
                        continue
                    if not (_is_cjk_char(pred.orig_char) and _is_cjk_char(pred.pred_char)):
                        continue
                    if pred.orig_char == pred.pred_char:
                        continue
                    block_offset = seg.start_offset + pred.char_index
                    if block_offset < 0 or block_offset >= len(block.text):
                        continue
                    if block.text[block_offset] != pred.orig_char:
                        continue
                    if not (math.isfinite(pred.pred_prob) and math.isfinite(pred.orig_prob)):
                        continue
                    if pred.pred_prob + _FLOAT_EPSILON < min_prob:
                        continue
                    if (pred.pred_prob - pred.orig_prob) + _FLOAT_EPSILON < min_margin:
                        continue

                    # Gate 2: Phonetic (exact/fuzzy pinyin) or visual confusion set.
                    confusable, match_kind = is_phonetic_or_visual_confusable(
                        pred.orig_char, pred.pred_char
                    )
                    if not confusable:
                        continue

                    # Gate 3: Whitelist, DB canonical terms, in-doc high-freq terms,
                    # standard codes, inline code/URLs, and block protected spans.
                    if _overlaps_merged(
                        block_offset,
                        block_offset + 1,
                        shielded_spans,
                        shielded_starts,
                    ):
                        continue

                    existing = block_edits.get(block_offset)
                    if existing is None or pred.pred_prob > existing.pred_prob:
                        block_edits[block_offset] = _AcceptedCharEdit(
                            offset=block_offset,
                            orig_char=pred.orig_char,
                            pred_char=pred.pred_char,
                            pred_prob=pred.pred_prob,
                            orig_prob=pred.orig_prob,
                            match_kind=match_kind,
                        )

            completed_segments += len(batch)
            if on_progress is not None:
                on_progress(completed_segments, total_segments)

            if cancel_event is not None and cancel_event.is_set():
                break

        # Gate 4: Group contiguous character edits within each block and emit tiered DraftIssues.
        issues: list[DraftIssue] = []
        ordered_block_ids = sorted(
            accepted_by_block.keys(),
            key=lambda bid: block_order_map.get(bid, 0),
        )
        for block_id in ordered_block_ids:
            edits_map = accepted_by_block[block_id]
            if not edits_map:
                continue
            block = block_by_id[block_id]
            ordered_edits = [edits_map[off] for off in sorted(edits_map.keys())]

            groups: list[list[_AcceptedCharEdit]] = []
            for edit in ordered_edits:
                if groups and edit.offset == groups[-1][-1].offset + 1:
                    groups[-1].append(edit)
                else:
                    groups.append([edit])

            for group in groups:
                start_offset = group[0].offset
                end_offset = group[-1].offset + 1
                orig_span = "".join(e.orig_char for e in group)
                pred_span = "".join(e.pred_char for e in group)
                if block.text[start_offset:end_offset] != orig_span or orig_span == pred_span:
                    continue

                kinds = list(dict.fromkeys(e.match_kind for e in group))
                kind_label = "/".join(kinds)
                avg_prob = sum(e.pred_prob for e in group) / len(group)
                reason = (
                    f"离线谐音模型建议将「{orig_span}」改为「{pred_span}」"
                    f"（{kind_label}，模型置信度 {avg_prob:.0%}）"
                )
                issues.append(
                    DraftIssue(
                        block_id=block_id,
                        start_offset=start_offset,
                        end_offset=end_offset,
                        original_text=orig_span,
                        suggested_text=pred_span,
                        category="typo",
                        severity="warning",
                        source="lexicon",
                        reason=reason,
                        is_paragraph_level=False,
                        confidence=CSC_STANDALONE_CONFIDENCE,
                        rule_code=CSC_RULE_CODE,
                    )
                )

        return issues
