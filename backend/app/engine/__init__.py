from __future__ import annotations

from app.engine.builtin_data import BUILTIN_CONFUSIONS, BUILTIN_UNIT_RULES
from app.engine.csc_checker import (
    CSC_RULE_CODE,
    CscChecker,
    CscTokenPrediction,
    is_phonetic_or_visual_confusable,
)
from app.engine.desensitizer import Desensitizer, DesensitizeRule, DesensitizeSession
from app.engine.hard_rules import DEFAULT_ENABLED_RULES, HardRulesChecker
from app.engine.lexicon_checker import (
    LexiconChecker,
    extract_indoc_high_freq_terms,
    normalize_fuzzy_pinyin,
    normalize_fuzzy_syllable,
)
from app.engine.llm_reviewer import (
    LanPolicyViolationError,
    LlmEndpointConfig,
    LlmReviewer,
    OfflineModeViolationError,
    ReviewChunk,
    build_review_chunks,
    extract_top_doc_terms,
    test_endpoint_connectivity,
    validate_llm_egress,
)
from app.engine.merger import merge_issues

__all__ = [
    "BUILTIN_CONFUSIONS",
    "BUILTIN_UNIT_RULES",
    "CSC_RULE_CODE",
    "CscChecker",
    "CscTokenPrediction",
    "DEFAULT_ENABLED_RULES",
    "DesensitizeRule",
    "DesensitizeSession",
    "Desensitizer",
    "HardRulesChecker",
    "LanPolicyViolationError",
    "LexiconChecker",
    "LlmEndpointConfig",
    "LlmReviewer",
    "OfflineModeViolationError",
    "ReviewChunk",
    "build_review_chunks",
    "extract_indoc_high_freq_terms",
    "extract_top_doc_terms",
    "is_phonetic_or_visual_confusable",
    "merge_issues",
    "normalize_fuzzy_pinyin",
    "normalize_fuzzy_syllable",
    "test_endpoint_connectivity",
    "validate_llm_egress",
]
