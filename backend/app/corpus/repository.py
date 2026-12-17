from __future__ import annotations

import csv
import hashlib
import io
import json
import re
import sqlite3
import uuid
from pathlib import Path
from typing import Any, Literal

from app.corpus.miner import compute_pinyin, extract_terms_and_collocations
from app.db.database import (
    DEFAULT_ENABLED_RULES,
    DEFAULT_LLM_CHECKLIST,
    DEFAULT_LLM_SYSTEM_PROMPT,
    Database,
)
from app.documents.text_pdf_parser import parse_document

_VALID_TERM_TYPES: frozenset[str] = frozenset({"auto_mined", "manual_standard", "whitelist"})
_VALID_RULE_KINDS: frozenset[str] = frozenset({"typo", "confused_concept", "deprecated_term"})
_VALID_SEVERITIES: frozenset[str] = frozenset({"error", "warning", "info"})
_VALID_RULE_SOURCES: frozenset[str] = frozenset({"manual", "feedback"})
_VALID_FEEDBACK_ACTIONS: frozenset[str] = frozenset(
    {"accepted", "ignored", "whitelisted", "custom_fix"}
)
_VALID_DESENSITIZE_MATCH_TYPES: frozenset[str] = frozenset({"exact", "regex"})
_KEYWORD_SPLIT_RE = re.compile(r"[|;；,，]+")


def _new_id(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex[:12]}"


def _escape_like(value: str) -> str:
    return value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def _parse_bool(value: Any, default: bool = True) -> bool:
    if value is None:
        return default
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return bool(value)
    text = str(value).strip().lower()
    if text == "":
        return default
    if text in {"1", "true", "yes", "y", "on"}:
        return True
    if text in {"0", "false", "no", "n", "off"}:
        return False
    return default


def _parse_int(value: Any, default: int = 1, minimum: int = 0) -> int:
    if value is None or str(value).strip() == "":
        return default
    parsed = int(value)
    if parsed < minimum:
        raise ValueError(f"Integer value must be >= {minimum}, got {parsed}")
    return parsed


def _parse_context_keywords(raw: Any) -> list[str]:
    if raw is None:
        return []
    if isinstance(raw, list):
        return [str(item).strip() for item in raw if str(item).strip()]
    text = str(raw).strip()
    if not text:
        return []
    if text.startswith("["):
        parsed = json.loads(text)
        if not isinstance(parsed, list):
            raise ValueError("context_keywords JSON must be an array")
        return [str(item).strip() for item in parsed if str(item).strip()]
    return [part.strip() for part in _KEYWORD_SPLIT_RE.split(text) if part.strip()]


def _row_to_tag(row: sqlite3.Row) -> dict[str, Any]:
    return {
        "id": row["id"],
        "name": row["name"],
        "description": row["description"],
        "is_builtin_global": bool(row["is_builtin_global"]),
        "created_at": row["created_at"],
    }


def _row_to_document(row: sqlite3.Row) -> dict[str, Any]:
    return {
        "id": row["id"],
        "filename": row["filename"],
        "file_hash_sha256": row["file_hash_sha256"],
        "tag_id": row["tag_id"],
        "char_count": int(row["char_count"]),
        "term_extracted_count": int(row["term_extracted_count"]),
        "created_at": row["created_at"],
    }


def _row_to_term(row: sqlite3.Row) -> dict[str, Any]:
    return {
        "id": row["id"],
        "term": row["term"],
        "pinyin_full": row["pinyin_full"],
        "pinyin_initials": row["pinyin_initials"],
        "term_type": row["term_type"],
        "frequency": int(row["frequency"]),
        "doc_frequency": int(row["doc_frequency"]),
        "tag_id": row["tag_id"],
        "note": row["note"],
        "is_active": bool(row["is_active"]),
        "updated_at": row["updated_at"],
    }


def _row_to_collocation(row: sqlite3.Row) -> dict[str, Any]:
    return {
        "id": int(row["id"]),
        "left_term": row["left_term"],
        "right_term": row["right_term"],
        "frequency": int(row["frequency"]),
        "tag_id": row["tag_id"],
        "updated_at": row["updated_at"],
    }


def _row_to_confusion(row: sqlite3.Row) -> dict[str, Any]:
    raw_keywords = row["context_keywords_json"] or "[]"
    keywords = json.loads(raw_keywords)
    if not isinstance(keywords, list):
        keywords = []
    return {
        "id": row["id"],
        "wrong_text": row["wrong_text"],
        "canonical_text": row["canonical_text"],
        "rule_kind": row["rule_kind"],
        "context_keywords": [str(k) for k in keywords],
        "explanation": row["explanation"],
        "severity": row["severity"],
        "tag_id": row["tag_id"],
        "source": row["source"],
        "is_active": bool(row["is_active"]),
        "updated_at": row["updated_at"],
    }


def _row_to_desensitize_rule(row: sqlite3.Row) -> dict[str, Any]:
    return {
        "id": row["id"],
        "name": row["name"],
        "match_type": row["match_type"],
        "pattern": row["pattern"],
        "category": row["category"],
        "is_active": bool(row["is_active"]),
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
    }


def _ensure_tag_exists(conn: sqlite3.Connection, tag_id: str) -> None:
    row = conn.execute("SELECT 1 FROM lexicon_tags WHERE id = ?", (tag_id,)).fetchone()
    if row is None:
        raise ValueError(f"Unknown lexicon tag: {tag_id}")


class CorpusRepository:
    """SQLite repository for lexicon tags, historical corpus docs, terms, collocations,
    confusion rules, CSV/JSON import-export, and feedback evolution."""

    def __init__(self, db: Database) -> None:
        self.db = db

    # ------------------------------------------------------------------
    # Tags
    # ------------------------------------------------------------------
    def list_tags(self) -> list[dict[str, Any]]:
        with self.db.connect() as conn:
            rows = conn.execute(
                """
                SELECT id, name, description, is_builtin_global, created_at
                FROM lexicon_tags
                ORDER BY is_builtin_global DESC, created_at ASC, name ASC
                """
            ).fetchall()
            return [_row_to_tag(row) for row in rows]

    def create_tag(
        self,
        name: str,
        description: str = "",
        tag_id: str | None = None,
    ) -> dict[str, Any]:
        cleaned_name = name.strip()
        if not cleaned_name:
            raise ValueError("Tag name must not be empty")
        tid = (tag_id or "").strip() or _new_id("tag")
        with self.db.connect() as conn:
            try:
                conn.execute(
                    """
                    INSERT INTO lexicon_tags (id, name, description, is_builtin_global)
                    VALUES (?, ?, ?, 0)
                    """,
                    (tid, cleaned_name, description.strip()),
                )
            except sqlite3.IntegrityError as exc:
                raise ValueError(f"Tag already exists: {cleaned_name}") from exc
            row = conn.execute(
                "SELECT id, name, description, is_builtin_global, created_at FROM lexicon_tags WHERE id = ?",
                (tid,),
            ).fetchone()
            assert row is not None
            return _row_to_tag(row)

    def delete_tag(self, tag_id: str) -> None:
        if tag_id == "global":
            raise ValueError("Cannot delete builtin global lexicon tag")
        with self.db.connect() as conn:
            row = conn.execute(
                "SELECT id, is_builtin_global FROM lexicon_tags WHERE id = ?",
                (tag_id,),
            ).fetchone()
            if row is None:
                return
            if int(row["is_builtin_global"]) == 1:
                raise ValueError("Cannot delete builtin global lexicon tag")

            affected_profiles = [
                r["profile_id"]
                for r in conn.execute(
                    """
                    SELECT profile_id FROM profile_lexicon_tags
                    WHERE tag_id = ? AND is_primary_write_target = 1
                    """,
                    (tag_id,),
                ).fetchall()
            ]
            conn.execute("DELETE FROM lexicon_tags WHERE id = ?", (tag_id,))

            # Repair any review profile whose primary write target was the deleted tag.
            for profile_id in affected_profiles:
                remaining = conn.execute(
                    """
                    SELECT tag_id FROM profile_lexicon_tags
                    WHERE profile_id = ?
                    ORDER BY CASE WHEN tag_id = 'global' THEN 0 ELSE 1 END, tag_id ASC
                    """,
                    (profile_id,),
                ).fetchall()
                if remaining:
                    fallback_tag = remaining[0]["tag_id"]
                    conn.execute(
                        """
                        UPDATE profile_lexicon_tags
                        SET is_primary_write_target = CASE WHEN tag_id = ? THEN 1 ELSE 0 END
                        WHERE profile_id = ?
                        """,
                        (fallback_tag, profile_id),
                    )

    # ------------------------------------------------------------------
    # Historical report ingestion & corpus documents
    # ------------------------------------------------------------------
    def ingest_historical_report(
        self,
        file_path: Path,
        filename: str,
        tag_id: str = "global",
        min_freq: int = 2,
    ) -> dict[str, Any]:
        path = Path(file_path)
        raw_bytes = path.read_bytes()
        file_hash = hashlib.sha256(raw_bytes).hexdigest()

        # Fast-path duplicate check before parsing document text.
        with self.db.connect() as conn:
            _ensure_tag_exists(conn, tag_id)
            existing = conn.execute(
                """
                SELECT id, filename, tag_id, char_count, term_extracted_count
                FROM corpus_documents
                WHERE file_hash_sha256 = ? AND tag_id = ?
                """,
                (file_hash, tag_id),
            ).fetchone()
            if existing is not None:
                return {
                    "duplicate": True,
                    "document_id": existing["id"],
                    "filename": existing["filename"],
                    "tag_id": existing["tag_id"],
                    "char_count": int(existing["char_count"]),
                    "term_extracted_count": int(existing["term_extracted_count"]),
                    "mined_terms": [],
                }

        parsed = parse_document(path)
        texts = [block.text for block in parsed.blocks if block.text.strip()]
        mined_terms, mined_collocs = extract_terms_and_collocations(texts, min_freq=min_freq)

        doc_id = _new_id("doc")
        with self.db.connect() as conn:
            _ensure_tag_exists(conn, tag_id)
            existing = conn.execute(
                """
                SELECT id, filename, tag_id, char_count, term_extracted_count
                FROM corpus_documents
                WHERE file_hash_sha256 = ? AND tag_id = ?
                """,
                (file_hash, tag_id),
            ).fetchone()
            if existing is not None:
                return {
                    "duplicate": True,
                    "document_id": existing["id"],
                    "filename": existing["filename"],
                    "tag_id": existing["tag_id"],
                    "char_count": int(existing["char_count"]),
                    "term_extracted_count": int(existing["term_extracted_count"]),
                    "mined_terms": [],
                }

            conn.execute(
                """
                INSERT INTO corpus_documents (
                    id, filename, file_hash_sha256, tag_id, char_count, term_extracted_count
                )
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (doc_id, filename, file_hash, tag_id, parsed.char_count, len(mined_terms)),
            )

            for mt in mined_terms:
                conn.execute(
                    """
                    INSERT INTO lexicon_terms (
                        id, term, pinyin_full, pinyin_initials, term_type,
                        frequency, doc_frequency, tag_id, note, is_active
                    )
                    VALUES (?, ?, ?, ?, 'auto_mined', ?, 1, ?, '', 1)
                    ON CONFLICT(tag_id, term) DO UPDATE SET
                        frequency = lexicon_terms.frequency + excluded.frequency,
                        doc_frequency = lexicon_terms.doc_frequency + 1,
                        pinyin_full = CASE
                            WHEN lexicon_terms.pinyin_full = '' THEN excluded.pinyin_full
                            ELSE lexicon_terms.pinyin_full
                        END,
                        pinyin_initials = CASE
                            WHEN lexicon_terms.pinyin_initials = '' THEN excluded.pinyin_initials
                            ELSE lexicon_terms.pinyin_initials
                        END,
                        updated_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
                    """,
                    (
                        _new_id("term"),
                        mt.term,
                        mt.pinyin_full,
                        mt.pinyin_initials,
                        mt.frequency,
                        tag_id,
                    ),
                )

            for mc in mined_collocs:
                conn.execute(
                    """
                    INSERT INTO term_collocations (left_term, right_term, frequency, tag_id)
                    VALUES (?, ?, ?, ?)
                    ON CONFLICT(tag_id, left_term, right_term) DO UPDATE SET
                        frequency = term_collocations.frequency + excluded.frequency,
                        updated_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
                    """,
                    (mc.left_term, mc.right_term, mc.frequency, tag_id),
                )

        return {
            "duplicate": False,
            "document_id": doc_id,
            "filename": filename,
            "tag_id": tag_id,
            "char_count": parsed.char_count,
            "term_extracted_count": len(mined_terms),
            "mined_terms": [
                {
                    "term": mt.term,
                    "pinyin_full": mt.pinyin_full,
                    "pinyin_initials": mt.pinyin_initials,
                    "frequency": mt.frequency,
                }
                for mt in mined_terms
            ],
        }

    def list_documents(self, tag_id: str | None = None) -> list[dict[str, Any]]:
        with self.db.connect() as conn:
            if tag_id is not None:
                rows = conn.execute(
                    """
                    SELECT id, filename, file_hash_sha256, tag_id,
                           char_count, term_extracted_count, created_at
                    FROM corpus_documents
                    WHERE tag_id = ?
                    ORDER BY created_at DESC, id DESC
                    """,
                    (tag_id,),
                ).fetchall()
            else:
                rows = conn.execute(
                    """
                    SELECT id, filename, file_hash_sha256, tag_id,
                           char_count, term_extracted_count, created_at
                    FROM corpus_documents
                    ORDER BY created_at DESC, id DESC
                    """
                ).fetchall()
            return [_row_to_document(row) for row in rows]

    # ------------------------------------------------------------------
    # Lexicon terms
    # ------------------------------------------------------------------
    def list_terms(
        self,
        tag_id: str | None = None,
        term_type: str | None = None,
        q: str | None = None,
        active_only: bool = False,
        tag_ids: list[str] | None = None,
    ) -> list[dict[str, Any]]:
        clauses: list[str] = []
        params: list[Any] = []

        if tag_id is not None:
            clauses.append("tag_id = ?")
            params.append(tag_id)
        elif tag_ids is not None:
            if not tag_ids:
                return []
            placeholders = ",".join("?" for _ in tag_ids)
            clauses.append(f"tag_id IN ({placeholders})")
            params.extend(tag_ids)

        if term_type is not None:
            clauses.append("term_type = ?")
            params.append(term_type)

        if active_only:
            clauses.append("is_active = 1")

        if q is not None and q.strip():
            like = f"%{_escape_like(q.strip())}%"
            clauses.append(
                "(LOWER(term) LIKE LOWER(?) ESCAPE '\\' "
                "OR LOWER(pinyin_full) LIKE LOWER(?) ESCAPE '\\' "
                "OR LOWER(pinyin_initials) LIKE LOWER(?) ESCAPE '\\' "
                "OR LOWER(note) LIKE LOWER(?) ESCAPE '\\')"
            )
            params.extend([like, like, like, like])

        where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        sql = f"""
            SELECT id, term, pinyin_full, pinyin_initials, term_type,
                   frequency, doc_frequency, tag_id, note, is_active, updated_at
            FROM lexicon_terms
            {where_sql}
            ORDER BY frequency DESC, term ASC
        """
        with self.db.connect() as conn:
            rows = conn.execute(sql, params).fetchall()
            return [_row_to_term(row) for row in rows]

    def _upsert_term_in_conn(
        self,
        conn: sqlite3.Connection,
        *,
        term: str,
        term_type: str = "manual_standard",
        frequency: int = 1,
        doc_frequency: int = 1,
        tag_id: str = "global",
        note: str = "",
        is_active: bool = True,
        pinyin_full: str | None = None,
        pinyin_initials: str | None = None,
    ) -> dict[str, Any]:
        cleaned_term = term.strip()
        if not cleaned_term:
            raise ValueError("Term must not be empty")
        if term_type not in _VALID_TERM_TYPES:
            raise ValueError(f"Invalid term_type: {term_type}")
        if frequency < 0 or doc_frequency < 0:
            raise ValueError("frequency and doc_frequency must be >= 0")

        _ensure_tag_exists(conn, tag_id)

        has_full = pinyin_full is not None and pinyin_full.strip() != ""
        has_init = pinyin_initials is not None and pinyin_initials.strip() != ""
        if not has_full or not has_init:
            auto_full, auto_init = compute_pinyin(cleaned_term)
            resolved_full = pinyin_full.strip() if has_full and pinyin_full is not None else auto_full
            resolved_init = pinyin_initials.strip() if has_init and pinyin_initials is not None else auto_init
        else:
            resolved_full = pinyin_full.strip()
            resolved_init = pinyin_initials.strip()

        conn.execute(
            """
            INSERT INTO lexicon_terms (
                id, term, pinyin_full, pinyin_initials, term_type,
                frequency, doc_frequency, tag_id, note, is_active
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(tag_id, term) DO UPDATE SET
                pinyin_full = excluded.pinyin_full,
                pinyin_initials = excluded.pinyin_initials,
                term_type = excluded.term_type,
                frequency = excluded.frequency,
                doc_frequency = excluded.doc_frequency,
                note = excluded.note,
                is_active = excluded.is_active,
                updated_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
            """,
            (
                _new_id("term"),
                cleaned_term,
                resolved_full,
                resolved_init,
                term_type,
                int(frequency),
                int(doc_frequency),
                tag_id,
                note.strip(),
                1 if is_active else 0,
            ),
        )
        row = conn.execute(
            """
            SELECT id, term, pinyin_full, pinyin_initials, term_type,
                   frequency, doc_frequency, tag_id, note, is_active, updated_at
            FROM lexicon_terms
            WHERE tag_id = ? AND term = ?
            """,
            (tag_id, cleaned_term),
        ).fetchone()
        assert row is not None
        return _row_to_term(row)

    def upsert_term(
        self,
        term: str,
        term_type: str = "manual_standard",
        frequency: int = 1,
        doc_frequency: int = 1,
        tag_id: str = "global",
        note: str = "",
        is_active: bool = True,
        pinyin_full: str | None = None,
        pinyin_initials: str | None = None,
    ) -> dict[str, Any]:
        with self.db.connect() as conn:
            return self._upsert_term_in_conn(
                conn,
                term=term,
                term_type=term_type,
                frequency=frequency,
                doc_frequency=doc_frequency,
                tag_id=tag_id,
                note=note,
                is_active=is_active,
                pinyin_full=pinyin_full,
                pinyin_initials=pinyin_initials,
            )

    def delete_term(self, term_id: str) -> None:
        with self.db.connect() as conn:
            conn.execute("DELETE FROM lexicon_terms WHERE id = ?", (term_id,))

    # ------------------------------------------------------------------
    # Confusion rules
    # ------------------------------------------------------------------
    def list_confusion_rules(
        self,
        tag_id: str | None = None,
        rule_kind: str | None = None,
        q: str | None = None,
        active_only: bool = False,
        tag_ids: list[str] | None = None,
    ) -> list[dict[str, Any]]:
        clauses: list[str] = []
        params: list[Any] = []

        if tag_id is not None:
            clauses.append("tag_id = ?")
            params.append(tag_id)
        elif tag_ids is not None:
            if not tag_ids:
                return []
            placeholders = ",".join("?" for _ in tag_ids)
            clauses.append(f"tag_id IN ({placeholders})")
            params.extend(tag_ids)

        if rule_kind is not None:
            clauses.append("rule_kind = ?")
            params.append(rule_kind)

        if active_only:
            clauses.append("is_active = 1")

        if q is not None and q.strip():
            like = f"%{_escape_like(q.strip())}%"
            clauses.append(
                "(LOWER(wrong_text) LIKE LOWER(?) ESCAPE '\\' "
                "OR LOWER(canonical_text) LIKE LOWER(?) ESCAPE '\\' "
                "OR LOWER(explanation) LIKE LOWER(?) ESCAPE '\\' "
                "OR LOWER(context_keywords_json) LIKE LOWER(?) ESCAPE '\\')"
            )
            params.extend([like, like, like, like])

        where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        sql = f"""
            SELECT id, wrong_text, canonical_text, rule_kind, context_keywords_json,
                   explanation, severity, tag_id, source, is_active, updated_at
            FROM confusion_rules
            {where_sql}
            ORDER BY updated_at DESC, wrong_text ASC
        """
        with self.db.connect() as conn:
            rows = conn.execute(sql, params).fetchall()
            return [_row_to_confusion(row) for row in rows]

    def _upsert_confusion_in_conn(
        self,
        conn: sqlite3.Connection,
        *,
        wrong_text: str,
        canonical_text: str,
        rule_kind: str = "typo",
        context_keywords: list[str] | None = None,
        explanation: str = "",
        severity: str = "warning",
        tag_id: str = "global",
        source: str = "manual",
        is_active: bool = True,
        rule_id: str | None = None,
    ) -> dict[str, Any]:
        cleaned_wrong = wrong_text.strip()
        cleaned_canonical = canonical_text.strip()
        if not cleaned_wrong:
            raise ValueError("wrong_text must not be empty")
        if rule_kind not in _VALID_RULE_KINDS:
            raise ValueError(f"Invalid rule_kind: {rule_kind}")
        if not cleaned_canonical and rule_kind == "typo":
            raise ValueError("canonical_text must not be empty for typo rules")
        if severity not in _VALID_SEVERITIES:
            raise ValueError(f"Invalid severity: {severity}")
        if source not in _VALID_RULE_SOURCES:
            raise ValueError(f"Invalid source: {source}")

        _ensure_tag_exists(conn, tag_id)

        keywords = [str(k).strip() for k in (context_keywords or []) if str(k).strip()]
        keywords_json = json.dumps(keywords, ensure_ascii=False)

        if rule_id is not None:
            existing = conn.execute(
                "SELECT id FROM confusion_rules WHERE id = ?",
                (rule_id,),
            ).fetchone()
            if existing is not None:
                try:
                    conn.execute(
                        """
                        UPDATE confusion_rules
                        SET wrong_text = ?,
                            canonical_text = ?,
                            rule_kind = ?,
                            context_keywords_json = ?,
                            explanation = ?,
                            severity = ?,
                            tag_id = ?,
                            source = ?,
                            is_active = ?,
                            updated_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
                        WHERE id = ?
                        """,
                        (
                            cleaned_wrong,
                            cleaned_canonical,
                            rule_kind,
                            keywords_json,
                            explanation.strip(),
                            severity,
                            tag_id,
                            source,
                            1 if is_active else 0,
                            rule_id,
                        ),
                    )
                except sqlite3.IntegrityError as exc:
                    raise ValueError(
                        f"Duplicate confusion rule ({tag_id}, {cleaned_wrong} -> {cleaned_canonical})"
                    ) from exc
                row = conn.execute(
                    """
                    SELECT id, wrong_text, canonical_text, rule_kind, context_keywords_json,
                           explanation, severity, tag_id, source, is_active, updated_at
                    FROM confusion_rules
                    WHERE id = ?
                    """,
                    (rule_id,),
                ).fetchone()
                assert row is not None
                return _row_to_confusion(row)

        rid = (rule_id or "").strip() or _new_id("rule")
        conn.execute(
            """
            INSERT INTO confusion_rules (
                id, wrong_text, canonical_text, rule_kind, context_keywords_json,
                explanation, severity, tag_id, source, is_active
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(tag_id, wrong_text, canonical_text) DO UPDATE SET
                rule_kind = excluded.rule_kind,
                context_keywords_json = excluded.context_keywords_json,
                explanation = excluded.explanation,
                severity = excluded.severity,
                source = excluded.source,
                is_active = excluded.is_active,
                updated_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
            """,
            (
                rid,
                cleaned_wrong,
                cleaned_canonical,
                rule_kind,
                keywords_json,
                explanation.strip(),
                severity,
                tag_id,
                source,
                1 if is_active else 0,
            ),
        )
        row = conn.execute(
            """
            SELECT id, wrong_text, canonical_text, rule_kind, context_keywords_json,
                   explanation, severity, tag_id, source, is_active, updated_at
            FROM confusion_rules
            WHERE tag_id = ? AND wrong_text = ? AND canonical_text = ?
            """,
            (tag_id, cleaned_wrong, cleaned_canonical),
        ).fetchone()
        assert row is not None
        return _row_to_confusion(row)

    def upsert_confusion_rule(
        self,
        wrong_text: str,
        canonical_text: str,
        rule_kind: str = "typo",
        context_keywords: list[str] | None = None,
        explanation: str = "",
        severity: str = "warning",
        tag_id: str = "global",
        source: str = "manual",
        is_active: bool = True,
        rule_id: str | None = None,
    ) -> dict[str, Any]:
        with self.db.connect() as conn:
            return self._upsert_confusion_in_conn(
                conn,
                wrong_text=wrong_text,
                canonical_text=canonical_text,
                rule_kind=rule_kind,
                context_keywords=context_keywords,
                explanation=explanation,
                severity=severity,
                tag_id=tag_id,
                source=source,
                is_active=is_active,
                rule_id=rule_id,
            )

    def delete_confusion_rule(self, rule_id: str) -> None:
        with self.db.connect() as conn:
            conn.execute("DELETE FROM confusion_rules WHERE id = ?", (rule_id,))

    # ------------------------------------------------------------------
    # Collocations
    # ------------------------------------------------------------------
    def list_collocations(
        self,
        tag_id: str | None = None,
        limit: int = 200,
        tag_ids: list[str] | None = None,
    ) -> list[dict[str, Any]]:
        if limit <= 0:
            return []
        clauses: list[str] = []
        params: list[Any] = []

        if tag_id is not None:
            clauses.append("tag_id = ?")
            params.append(tag_id)
        elif tag_ids is not None:
            if not tag_ids:
                return []
            placeholders = ",".join("?" for _ in tag_ids)
            clauses.append(f"tag_id IN ({placeholders})")
            params.extend(tag_ids)

        where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        sql = f"""
            SELECT id, left_term, right_term, frequency, tag_id, updated_at
            FROM term_collocations
            {where_sql}
            ORDER BY frequency DESC, left_term ASC, right_term ASC
            LIMIT ?
        """
        params.append(int(limit))
        with self.db.connect() as conn:
            rows = conn.execute(sql, params).fetchall()
            return [_row_to_collocation(row) for row in rows]

    # ------------------------------------------------------------------
    # CSV & JSON Import / Export
    # ------------------------------------------------------------------
    def export_terms(
        self,
        fmt: Literal["csv", "json"],
        tag_id: str | None = None,
    ) -> str:
        terms = self.list_terms(tag_id=tag_id)
        if fmt == "csv":
            buf = io.StringIO()
            buf.write("\ufeff")
            fieldnames = [
                "term",
                "term_type",
                "frequency",
                "doc_frequency",
                "note",
                "is_active",
                "pinyin_full",
                "pinyin_initials",
            ]
            writer = csv.DictWriter(buf, fieldnames=fieldnames, lineterminator="\n")
            writer.writeheader()
            for item in terms:
                writer.writerow(
                    {
                        "term": item["term"],
                        "term_type": item["term_type"],
                        "frequency": item["frequency"],
                        "doc_frequency": item["doc_frequency"],
                        "note": item["note"],
                        "is_active": "true" if item["is_active"] else "false",
                        "pinyin_full": item["pinyin_full"],
                        "pinyin_initials": item["pinyin_initials"],
                    }
                )
            return buf.getvalue()
        if fmt == "json":
            payload = [
                {
                    "term": item["term"],
                    "term_type": item["term_type"],
                    "frequency": item["frequency"],
                    "doc_frequency": item["doc_frequency"],
                    "note": item["note"],
                    "is_active": item["is_active"],
                    "pinyin_full": item["pinyin_full"],
                    "pinyin_initials": item["pinyin_initials"],
                }
                for item in terms
            ]
            return json.dumps(payload, ensure_ascii=False, indent=2)
        raise ValueError(f"Unsupported export format: {fmt}")

    def import_terms(
        self,
        content: str,
        fmt: Literal["csv", "json"],
        tag_id: str = "global",
    ) -> int:
        cleaned = content.lstrip("\ufeff")
        records: list[dict[str, Any]] = []

        if fmt == "csv":
            reader = csv.DictReader(io.StringIO(cleaned))
            for row in reader:
                if not row:
                    continue
                term_val = (row.get("term") or "").strip()
                if not term_val:
                    continue
                records.append(row)
        elif fmt == "json":
            parsed = json.loads(cleaned)
            if isinstance(parsed, dict) and isinstance(parsed.get("terms"), list):
                parsed = parsed["terms"]
            if not isinstance(parsed, list):
                raise ValueError("JSON terms import payload must be a list")
            for entry in parsed:
                if isinstance(entry, str):
                    if entry.strip():
                        records.append({"term": entry.strip()})
                elif isinstance(entry, dict):
                    term_val = str(entry.get("term") or "").strip()
                    if term_val:
                        records.append(entry)
                else:
                    raise ValueError("Each term entry must be an object or string")
        else:
            raise ValueError(f"Unsupported import format: {fmt}")

        imported = 0
        with self.db.connect() as conn:
            _ensure_tag_exists(conn, tag_id)
            for rec in records:
                raw_term_type = str(rec.get("term_type") or "manual_standard").strip() or "manual_standard"
                raw_py_full = rec.get("pinyin_full")
                raw_py_init = rec.get("pinyin_initials")
                py_full = str(raw_py_full).strip() if raw_py_full is not None and str(raw_py_full).strip() else None
                py_init = str(raw_py_init).strip() if raw_py_init is not None and str(raw_py_init).strip() else None
                self._upsert_term_in_conn(
                    conn,
                    term=str(rec["term"]),
                    term_type=raw_term_type,
                    frequency=_parse_int(rec.get("frequency"), default=1, minimum=0),
                    doc_frequency=_parse_int(rec.get("doc_frequency"), default=1, minimum=0),
                    tag_id=tag_id,
                    note=str(rec.get("note") or ""),
                    is_active=_parse_bool(rec.get("is_active"), default=True),
                    pinyin_full=py_full,
                    pinyin_initials=py_init,
                )
                imported += 1
        return imported

    def export_confusions(
        self,
        fmt: Literal["csv", "json"],
        tag_id: str | None = None,
    ) -> str:
        rules = self.list_confusion_rules(tag_id=tag_id)
        if fmt == "csv":
            buf = io.StringIO()
            buf.write("\ufeff")
            fieldnames = [
                "wrong_text",
                "canonical_text",
                "rule_kind",
                "context_keywords",
                "explanation",
                "severity",
                "source",
                "is_active",
            ]
            writer = csv.DictWriter(buf, fieldnames=fieldnames, lineterminator="\n")
            writer.writeheader()
            for item in rules:
                writer.writerow(
                    {
                        "wrong_text": item["wrong_text"],
                        "canonical_text": item["canonical_text"],
                        "rule_kind": item["rule_kind"],
                        "context_keywords": "|".join(item["context_keywords"]),
                        "explanation": item["explanation"],
                        "severity": item["severity"],
                        "source": item["source"],
                        "is_active": "true" if item["is_active"] else "false",
                    }
                )
            return buf.getvalue()
        if fmt == "json":
            payload = [
                {
                    "wrong_text": item["wrong_text"],
                    "canonical_text": item["canonical_text"],
                    "rule_kind": item["rule_kind"],
                    "context_keywords": item["context_keywords"],
                    "explanation": item["explanation"],
                    "severity": item["severity"],
                    "source": item["source"],
                    "is_active": item["is_active"],
                }
                for item in rules
            ]
            return json.dumps(payload, ensure_ascii=False, indent=2)
        raise ValueError(f"Unsupported export format: {fmt}")

    def import_confusions(
        self,
        content: str,
        fmt: Literal["csv", "json"],
        tag_id: str = "global",
    ) -> int:
        cleaned = content.lstrip("\ufeff")
        records: list[dict[str, Any]] = []

        if fmt == "csv":
            reader = csv.DictReader(io.StringIO(cleaned))
            for row in reader:
                if not row:
                    continue
                if not (row.get("wrong_text") or "").strip():
                    continue
                records.append(row)
        elif fmt == "json":
            parsed = json.loads(cleaned)
            if isinstance(parsed, dict):
                if isinstance(parsed.get("confusions"), list):
                    parsed = parsed["confusions"]
                elif isinstance(parsed.get("rules"), list):
                    parsed = parsed["rules"]
            if not isinstance(parsed, list):
                raise ValueError("JSON confusions import payload must be a list")
            for entry in parsed:
                if not isinstance(entry, dict):
                    raise ValueError("Each confusion rule entry must be an object")
                if str(entry.get("wrong_text") or "").strip():
                    records.append(entry)
        else:
            raise ValueError(f"Unsupported import format: {fmt}")

        imported = 0
        with self.db.connect() as conn:
            _ensure_tag_exists(conn, tag_id)
            for rec in records:
                self._upsert_confusion_in_conn(
                    conn,
                    wrong_text=str(rec.get("wrong_text") or ""),
                    canonical_text=str(rec.get("canonical_text") or ""),
                    rule_kind=str(rec.get("rule_kind") or "typo").strip() or "typo",
                    context_keywords=_parse_context_keywords(rec.get("context_keywords")),
                    explanation=str(rec.get("explanation") or ""),
                    severity=str(rec.get("severity") or "warning").strip() or "warning",
                    tag_id=tag_id,
                    source=str(rec.get("source") or "manual").strip() or "manual",
                    is_active=_parse_bool(rec.get("is_active"), default=True),
                )
                imported += 1
        return imported

    # ------------------------------------------------------------------
    # Feedback & auto-evolution
    # ------------------------------------------------------------------
    def record_feedback(
        self,
        session_id: str,
        issue_id: str,
        action: str,
        wrong_text: str,
        canonical_text: str | None,
        tag_id: str,
        promote_to_rule: bool = False,
    ) -> dict[str, Any]:
        if action not in _VALID_FEEDBACK_ACTIONS:
            raise ValueError(f"Invalid feedback action: {action}")
        cleaned_wrong = wrong_text.strip()
        if not cleaned_wrong:
            raise ValueError("wrong_text must not be empty")
        canonical_clean: str | None = None
        if canonical_text is not None:
            stripped = canonical_text.strip()
            canonical_clean = stripped if stripped else None

        event_id = _new_id("fb")
        whitelisted_term: dict[str, Any] | None = None
        promoted_rule: dict[str, Any] | None = None

        with self.db.connect() as conn:
            _ensure_tag_exists(conn, tag_id)
            conn.execute(
                """
                INSERT INTO feedback_events (
                    id, session_id, issue_id, action, wrong_text, canonical_text, tag_id
                )
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (event_id, session_id, issue_id, action, cleaned_wrong, canonical_clean, tag_id),
            )
            ev_row = conn.execute(
                "SELECT created_at FROM feedback_events WHERE id = ?",
                (event_id,),
            ).fetchone()
            assert ev_row is not None
            created_at = ev_row["created_at"]

            if action == "whitelisted":
                existing_term = conn.execute(
                    """
                    SELECT frequency, doc_frequency, note
                    FROM lexicon_terms
                    WHERE tag_id = ? AND term = ?
                    """,
                    (tag_id, cleaned_wrong),
                ).fetchone()
                freq = max(int(existing_term["frequency"]), 1) if existing_term is not None else 1
                doc_freq = (
                    max(int(existing_term["doc_frequency"]), 1)
                    if existing_term is not None
                    else 1
                )
                note = (
                    existing_term["note"]
                    if existing_term is not None and existing_term["note"]
                    else "来自审校白名单反馈"
                )
                whitelisted_term = self._upsert_term_in_conn(
                    conn,
                    term=cleaned_wrong,
                    term_type="whitelist",
                    frequency=freq,
                    doc_frequency=doc_freq,
                    tag_id=tag_id,
                    note=note,
                    is_active=True,
                )

            should_promote = False
            if (
                action in ("accepted", "custom_fix")
                and canonical_clean
                and canonical_clean != cleaned_wrong
            ):
                if promote_to_rule:
                    should_promote = True
                else:
                    pair_count = int(
                        conn.execute(
                            """
                            SELECT COUNT(*) FROM feedback_events
                            WHERE tag_id = ? AND wrong_text = ? AND canonical_text = ?
                              AND action IN ('accepted', 'custom_fix')
                            """,
                            (tag_id, cleaned_wrong, canonical_clean),
                        ).fetchone()[0]
                    )
                    if pair_count >= 3:
                        should_promote = True

            if should_promote and canonical_clean is not None:
                existing_rule = conn.execute(
                    """
                    SELECT id FROM confusion_rules
                    WHERE tag_id = ? AND wrong_text = ? AND canonical_text = ?
                    """,
                    (tag_id, cleaned_wrong, canonical_clean),
                ).fetchone()
                if existing_rule is not None:
                    conn.execute(
                        """
                        UPDATE confusion_rules
                        SET is_active = 1,
                            updated_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
                        WHERE id = ?
                        """,
                        (existing_rule["id"],),
                    )
                    rule_row = conn.execute(
                        """
                        SELECT id, wrong_text, canonical_text, rule_kind, context_keywords_json,
                               explanation, severity, tag_id, source, is_active, updated_at
                        FROM confusion_rules
                        WHERE id = ?
                        """,
                        (existing_rule["id"],),
                    ).fetchone()
                    assert rule_row is not None
                    promoted_rule = _row_to_confusion(rule_row)
                else:
                    promoted_rule = self._upsert_confusion_in_conn(
                        conn,
                        wrong_text=cleaned_wrong,
                        canonical_text=canonical_clean,
                        rule_kind="typo",
                        context_keywords=[],
                        explanation="由审校反馈自动沉淀",
                        severity="warning",
                        tag_id=tag_id,
                        source="feedback",
                        is_active=True,
                    )

        return {
            "id": event_id,
            "session_id": session_id,
            "issue_id": issue_id,
            "action": action,
            "wrong_text": cleaned_wrong,
            "canonical_text": canonical_clean,
            "tag_id": tag_id,
            "created_at": created_at,
            "whitelisted_term": whitelisted_term,
            "promoted_rule": promoted_rule,
        }


class ProfileRepository:
    """SQLite repository for review profiles (with M:N lexicon tag bindings) and
    desensitization rules."""

    def __init__(self, db: Database) -> None:
        self.db = db

    def _hydrate_profile(self, conn: sqlite3.Connection, row: sqlite3.Row) -> dict[str, Any]:
        tag_rows = conn.execute(
            """
            SELECT tag_id, is_primary_write_target
            FROM profile_lexicon_tags
            WHERE profile_id = ?
            ORDER BY is_primary_write_target DESC,
                     CASE WHEN tag_id = 'global' THEN 0 ELSE 1 END,
                     tag_id ASC
            """,
            (row["id"],),
        ).fetchall()
        tag_ids = [r["tag_id"] for r in tag_rows]
        primary_tag_id = next(
            (r["tag_id"] for r in tag_rows if int(r["is_primary_write_target"]) == 1),
            None,
        )
        enabled_rules = json.loads(row["enabled_rules_json"] or "{}")
        llm_checklist = json.loads(row["llm_checklist_json"] or "[]")
        return {
            "id": row["id"],
            "name": row["name"],
            "description": row["description"],
            "enabled_rules": enabled_rules if isinstance(enabled_rules, dict) else {},
            "llm_system_prompt": row["llm_system_prompt"],
            "llm_checklist": llm_checklist if isinstance(llm_checklist, list) else [],
            "is_default": bool(row["is_default"]),
            "tag_ids": tag_ids,
            "primary_tag_id": primary_tag_id,
            "created_at": row["created_at"],
            "updated_at": row["updated_at"],
        }

    def _bind_tags_in_conn(
        self,
        conn: sqlite3.Connection,
        profile_id: str,
        tag_ids: list[str],
        primary_tag_id: str | None = None,
    ) -> None:
        exists = conn.execute(
            "SELECT 1 FROM review_profiles WHERE id = ?",
            (profile_id,),
        ).fetchone()
        if exists is None:
            raise KeyError(f"Profile not found: {profile_id}")

        unique_tags = list(dict.fromkeys(tag_ids))
        for tid in unique_tags:
            _ensure_tag_exists(conn, tid)

        if not unique_tags:
            if primary_tag_id is not None:
                raise ValueError("primary_tag_id cannot be set when tag_ids is empty")
            effective_primary: str | None = None
        else:
            if primary_tag_id is None:
                effective_primary = unique_tags[0]
            else:
                if primary_tag_id not in unique_tags:
                    raise ValueError(
                        f"primary_tag_id {primary_tag_id!r} must be included in tag_ids"
                    )
                effective_primary = primary_tag_id

        conn.execute(
            "DELETE FROM profile_lexicon_tags WHERE profile_id = ?",
            (profile_id,),
        )
        if unique_tags:
            conn.executemany(
                """
                INSERT INTO profile_lexicon_tags (profile_id, tag_id, is_primary_write_target)
                VALUES (?, ?, ?)
                """,
                [
                    (profile_id, tid, 1 if tid == effective_primary else 0)
                    for tid in unique_tags
                ],
            )
        conn.execute(
            """
            UPDATE review_profiles
            SET updated_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
            WHERE id = ?
            """,
            (profile_id,),
        )

    def list_profiles(self) -> list[dict[str, Any]]:
        with self.db.connect() as conn:
            rows = conn.execute(
                """
                SELECT id, name, description, enabled_rules_json, llm_system_prompt,
                       llm_checklist_json, is_default, created_at, updated_at
                FROM review_profiles
                ORDER BY is_default DESC, created_at ASC, name ASC
                """
            ).fetchall()
            return [self._hydrate_profile(conn, row) for row in rows]

    def get_profile(self, profile_id: str) -> dict[str, Any]:
        with self.db.connect() as conn:
            row = conn.execute(
                """
                SELECT id, name, description, enabled_rules_json, llm_system_prompt,
                       llm_checklist_json, is_default, created_at, updated_at
                FROM review_profiles
                WHERE id = ?
                """,
                (profile_id,),
            ).fetchone()
            if row is None:
                raise KeyError(f"Profile not found: {profile_id}")
            return self._hydrate_profile(conn, row)

    def create_profile(
        self,
        name: str,
        description: str = "",
        enabled_rules: dict[str, bool] | None = None,
        llm_system_prompt: str | None = None,
        llm_checklist: list[str] | None = None,
        tag_ids: list[str] | None = None,
        primary_tag_id: str | None = None,
        profile_id: str | None = None,
    ) -> dict[str, Any]:
        cleaned_name = name.strip()
        if not cleaned_name:
            raise ValueError("Profile name must not be empty")
        pid = (profile_id or "").strip() or _new_id("prof")
        rules_payload = (
            dict(DEFAULT_ENABLED_RULES)
            if enabled_rules is None
            else {str(k): bool(v) for k, v in enabled_rules.items()}
        )
        prompt_payload = (
            DEFAULT_LLM_SYSTEM_PROMPT if llm_system_prompt is None else llm_system_prompt
        )
        checklist_payload = (
            list(DEFAULT_LLM_CHECKLIST)
            if llm_checklist is None
            else [str(item) for item in llm_checklist]
        )
        effective_tag_ids = ["global"] if tag_ids is None else list(tag_ids)

        with self.db.connect() as conn:
            try:
                conn.execute(
                    """
                    INSERT INTO review_profiles (
                        id, name, description, enabled_rules_json,
                        llm_system_prompt, llm_checklist_json, is_default
                    )
                    VALUES (?, ?, ?, ?, ?, ?, 0)
                    """,
                    (
                        pid,
                        cleaned_name,
                        description.strip(),
                        json.dumps(rules_payload, ensure_ascii=False),
                        prompt_payload,
                        json.dumps(checklist_payload, ensure_ascii=False),
                    ),
                )
            except sqlite3.IntegrityError as exc:
                raise ValueError(f"Profile already exists: {cleaned_name}") from exc

            self._bind_tags_in_conn(conn, pid, effective_tag_ids, primary_tag_id)
            row = conn.execute(
                """
                SELECT id, name, description, enabled_rules_json, llm_system_prompt,
                       llm_checklist_json, is_default, created_at, updated_at
                FROM review_profiles
                WHERE id = ?
                """,
                (pid,),
            ).fetchone()
            assert row is not None
            return self._hydrate_profile(conn, row)

    def update_profile(
        self,
        profile_id: str,
        name: str | None = None,
        description: str | None = None,
        enabled_rules: dict[str, bool] | None = None,
        llm_system_prompt: str | None = None,
        llm_checklist: list[str] | None = None,
        tag_ids: list[str] | None = None,
        primary_tag_id: str | None = None,
    ) -> dict[str, Any]:
        with self.db.connect() as conn:
            existing = conn.execute(
                "SELECT id FROM review_profiles WHERE id = ?",
                (profile_id,),
            ).fetchone()
            if existing is None:
                raise KeyError(f"Profile not found: {profile_id}")

            updates: list[str] = []
            params: list[Any] = []
            if name is not None:
                cleaned_name = name.strip()
                if not cleaned_name:
                    raise ValueError("Profile name must not be empty")
                updates.append("name = ?")
                params.append(cleaned_name)
            if description is not None:
                updates.append("description = ?")
                params.append(description.strip())
            if enabled_rules is not None:
                updates.append("enabled_rules_json = ?")
                params.append(
                    json.dumps(
                        {str(k): bool(v) for k, v in enabled_rules.items()},
                        ensure_ascii=False,
                    )
                )
            if llm_system_prompt is not None:
                updates.append("llm_system_prompt = ?")
                params.append(llm_system_prompt)
            if llm_checklist is not None:
                updates.append("llm_checklist_json = ?")
                params.append(
                    json.dumps([str(item) for item in llm_checklist], ensure_ascii=False)
                )

            if updates:
                updates.append("updated_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now')")
                params.append(profile_id)
                try:
                    conn.execute(
                        f"UPDATE review_profiles SET {', '.join(updates)} WHERE id = ?",
                        params,
                    )
                except sqlite3.IntegrityError as exc:
                    raise ValueError(f"Profile name conflict: {name}") from exc

            if tag_ids is not None:
                self._bind_tags_in_conn(conn, profile_id, tag_ids, primary_tag_id)
            elif primary_tag_id is not None:
                bound_tags = [
                    r["tag_id"]
                    for r in conn.execute(
                        "SELECT tag_id FROM profile_lexicon_tags WHERE profile_id = ?",
                        (profile_id,),
                    ).fetchall()
                ]
                if primary_tag_id not in bound_tags:
                    raise ValueError(
                        f"primary_tag_id {primary_tag_id!r} must be among currently bound tags"
                    )
                conn.execute(
                    """
                    UPDATE profile_lexicon_tags
                    SET is_primary_write_target = CASE WHEN tag_id = ? THEN 1 ELSE 0 END
                    WHERE profile_id = ?
                    """,
                    (primary_tag_id, profile_id),
                )
                conn.execute(
                    """
                    UPDATE review_profiles
                    SET updated_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
                    WHERE id = ?
                    """,
                    (profile_id,),
                )

            row = conn.execute(
                """
                SELECT id, name, description, enabled_rules_json, llm_system_prompt,
                       llm_checklist_json, is_default, created_at, updated_at
                FROM review_profiles
                WHERE id = ?
                """,
                (profile_id,),
            ).fetchone()
            assert row is not None
            return self._hydrate_profile(conn, row)

    def delete_profile(self, profile_id: str) -> None:
        if profile_id == "default":
            raise ValueError("Cannot delete default review profile")
        with self.db.connect() as conn:
            row = conn.execute(
                "SELECT id, is_default FROM review_profiles WHERE id = ?",
                (profile_id,),
            ).fetchone()
            if row is None:
                return
            if int(row["is_default"]) == 1:
                raise ValueError("Cannot delete default review profile")
            conn.execute("DELETE FROM review_profiles WHERE id = ?", (profile_id,))

    def bind_tags(
        self,
        profile_id: str,
        tag_ids: list[str],
        primary_tag_id: str | None = None,
    ) -> None:
        with self.db.connect() as conn:
            self._bind_tags_in_conn(conn, profile_id, tag_ids, primary_tag_id)

    # ------------------------------------------------------------------
    # Desensitize rules
    # ------------------------------------------------------------------
    def list_desensitize_rules(self, active_only: bool = False) -> list[dict[str, Any]]:
        where_sql = "WHERE is_active = 1" if active_only else ""
        with self.db.connect() as conn:
            rows = conn.execute(
                f"""
                SELECT id, name, match_type, pattern, category, is_active, created_at, updated_at
                FROM desensitize_rules
                {where_sql}
                ORDER BY created_at ASC, id ASC
                """
            ).fetchall()
            return [_row_to_desensitize_rule(row) for row in rows]

    def upsert_desensitize_rule(
        self,
        name: str,
        match_type: str,
        pattern: str,
        category: str = "SENSITIVE",
        is_active: bool = True,
        rule_id: str | None = None,
    ) -> dict[str, Any]:
        cleaned_name = name.strip()
        if not cleaned_name:
            raise ValueError("Desensitize rule name must not be empty")
        if match_type not in _VALID_DESENSITIZE_MATCH_TYPES:
            raise ValueError(f"Invalid match_type: {match_type}")
        if not pattern:
            raise ValueError("Desensitize rule pattern must not be empty")
        if match_type == "regex":
            try:
                re.compile(pattern)
            except re.error as exc:
                raise ValueError(f"Invalid regex pattern: {exc}") from exc

        cleaned_category = category.strip() or "SENSITIVE"
        rid = (rule_id or "").strip() or _new_id("des")

        with self.db.connect() as conn:
            conn.execute(
                """
                INSERT INTO desensitize_rules (
                    id, name, match_type, pattern, category, is_active
                )
                VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(id) DO UPDATE SET
                    name = excluded.name,
                    match_type = excluded.match_type,
                    pattern = excluded.pattern,
                    category = excluded.category,
                    is_active = excluded.is_active,
                    updated_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
                """,
                (rid, cleaned_name, match_type, pattern, cleaned_category, 1 if is_active else 0),
            )
            row = conn.execute(
                """
                SELECT id, name, match_type, pattern, category, is_active, created_at, updated_at
                FROM desensitize_rules
                WHERE id = ?
                """,
                (rid,),
            ).fetchone()
            assert row is not None
            return _row_to_desensitize_rule(row)

    def delete_desensitize_rule(self, rule_id: str) -> None:
        with self.db.connect() as conn:
            conn.execute("DELETE FROM desensitize_rules WHERE id = ?", (rule_id,))
