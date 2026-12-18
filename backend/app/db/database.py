from __future__ import annotations

import json
import sqlite3
import sys
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

SCHEMA_VERSION = 1

DEFAULT_ENABLED_RULES: dict[str, bool] = {
    "numbering_and_refs": True,
    "term_consistency": True,
    "undefined_acronym": False,
    "unit_casing": True,
    "punctuation_and_width": True,
}

DEFAULT_LLM_SYSTEM_PROMPT = (
    "你是一名严谨的技术报告审校专家。请检查给定技术文档片段中的同音/谐音真词错别字"
    "（如结合上下文应为“电极涂敷工艺”却误写为“电极屠夫工艺”）、专业术语错用、语病、语句规范、"
    "上下文概念误用与逻辑矛盾。原文中的脱敏占位符（如 [[ORG_01]]）必须原样保留，"
    "不要猜解或删除。请仅输出严格 JSON 数组，每项包含字段："
    "block_id, original_text, suggested_text, category, severity, reason。"
    "其中 original_text 必须精确摘录自对应块的原文；若未发现问题请输出 []。"
)

DEFAULT_LLM_CHECKLIST: list[str] = [
    "同音/谐音真词错别字检查（结合上下文及本文档高频术语，如“电极屠夫工艺”→“电极涂敷工艺”）",
    "语病、成分残缺与指代不明检查",
    "专业术语与易混概念的上下文准确性",
    "前后技术指标、数值与结论逻辑一致性",
    "工程技术文档表述规范性与严谨度",
]

# Built-in IPv4 regex kept intentionally broad at the regex layer; 4-level section/version
# false-positive suppression is applied semantically in DesensitizeSession so existing
# databases upgrade seamlessly without overwriting user-edited rules.
BUILTIN_IPV4_PATTERN = (
    r"(?<![0-9.])(?:(?:25[0-5]|2[0-4]\d|1?\d?\d)\.){3}"
    r"(?:25[0-5]|2[0-4]\d|1?\d?\d)(?![0-9]|\.[0-9])"
)

DEFAULT_DESENSITIZE_RULES: tuple[tuple[str, str, str, str, str, int], ...] = (
    (
        "builtin_ipv4",
        "IPv4 地址",
        "regex",
        BUILTIN_IPV4_PATTERN,
        "IP",
        1,
    ),
    (
        "builtin_email",
        "电子邮箱",
        "regex",
        r"(?<![A-Za-z0-9._%+-])[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}(?![A-Za-z0-9_-]|\.[A-Za-z0-9])",
        "EMAIL",
        1,
    ),
    (
        "builtin_cn_mobile",
        "中国大陆手机号",
        "regex",
        r"(?<!\d)1[3-9]\d{9}(?!\d)",
        "PHONE",
        1,
    ),
)


def _resolve_schema_sql_path() -> Path:
    direct = Path(__file__).with_name("schema.sql")
    if direct.is_file():
        return direct
    meipass = getattr(sys, "_MEIPASS", None)
    if meipass:
        bundled = Path(meipass) / "app" / "db" / "schema.sql"
        if bundled.is_file():
            return bundled
    return direct


class Database:
    """Thin SQLite WAL connection manager with schema bootstrap and idempotent seeds."""

    def __init__(self, db_path: Path) -> None:
        self.db_path = Path(db_path)

    @contextmanager
    def connect(self) -> Iterator[sqlite3.Connection]:
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(self.db_path, timeout=30.0)
        conn.row_factory = sqlite3.Row
        try:
            conn.execute("PRAGMA foreign_keys = ON;")
            conn.execute("PRAGMA busy_timeout = 30000;")
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    def init_schema(self) -> None:
        schema_sql = _resolve_schema_sql_path().read_text(encoding="utf-8")
        with self.connect() as conn:
            conn.executescript(schema_sql)
            conn.execute("PRAGMA foreign_keys = ON;")

            conn.execute(
                """
                INSERT OR IGNORE INTO lexicon_tags (id, name, description, is_builtin_global)
                VALUES (?, ?, ?, ?)
                """,
                ("global", "全局通用", "内置全局专业术语与白名单词库分组", 1),
            )
            conn.execute(
                """
                INSERT OR IGNORE INTO review_profiles (
                    id, name, description, enabled_rules_json,
                    llm_system_prompt, llm_checklist_json, is_default
                )
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    "default",
                    "默认技术报告规则包",
                    "适用于方案设计、测试验证与项目交付报告的标准校验配置",
                    json.dumps(DEFAULT_ENABLED_RULES, ensure_ascii=False),
                    DEFAULT_LLM_SYSTEM_PROMPT,
                    json.dumps(DEFAULT_LLM_CHECKLIST, ensure_ascii=False),
                    1,
                ),
            )
            conn.execute(
                """
                INSERT OR IGNORE INTO profile_lexicon_tags (
                    profile_id, tag_id, is_primary_write_target
                )
                VALUES (?, ?, ?)
                """,
                ("default", "global", 1),
            )
            conn.executemany(
                """
                INSERT OR IGNORE INTO desensitize_rules (
                    id, name, match_type, pattern, category, is_active
                )
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                DEFAULT_DESENSITIZE_RULES,
            )

            current_version = int(conn.execute("PRAGMA user_version").fetchone()[0])
            if current_version < SCHEMA_VERSION:
                conn.execute(f"PRAGMA user_version = {SCHEMA_VERSION};")
