from __future__ import annotations

from app.engine.builtin_data import BUILTIN_CONFUSIONS, BUILTIN_UNIT_RULES
from app.engine.desensitizer import DesensitizeRule, Desensitizer, DesensitizeSession
from app.engine.hard_rules import DEFAULT_ENABLED_RULES, HardRulesChecker
from app.engine.lexicon_checker import (
    LexiconChecker,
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
    test_endpoint_connectivity,
    validate_llm_egress,
)
from app.engine.merger import merge_issues

__all__ = [
    "BUILTIN_CONFUSIONS",
    "BUILTIN_UNIT_RULES",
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
    "merge_issues",
    "normalize_fuzzy_pinyin",
    "normalize_fuzzy_syllable",
    "test_endpoint_connectivity",
    "validate_llm_egress",
]
