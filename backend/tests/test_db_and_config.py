from __future__ import annotations

import re
import sqlite3

import pytest

import app
from app.config import RuntimeConfig
from app.db.crypto import SecretBox, mask_api_key
from app.db.database import Database
from app.models.schemas import (
    DocumentBlock,
    DraftIssue,
    EditOperation,
    ParsedDocument,
    ProtectedSpan,
    ReviewIssue,
    RuntimeStatus,
    TableContainer,
)
from tests.helpers import make_block, make_issue


def test_version_and_defaults(tmp_path):
    assert app.__version__ == "1.1.1"
    cfg = RuntimeConfig(data_dir=tmp_path)
    assert cfg.max_upload_bytes == 20 * 1024 * 1024
    assert cfg.offline_only is False and cfg.lan_llm_only is False
    assert cfg.static_dir is None


def test_safe_upload_path_blocks_traversal(tmp_path):
    cfg = RuntimeConfig(data_dir=tmp_path)
    for bad_name in [
        "../../etc/passwd",
        "../secret.docx",
        "/etc/passwd",
        "sub/dir.docx",
        "sub\\dir.docx",
        "",
        "   ",
        ".",
        "..",
        " . ",
        " .. ",
        "bad\x00name.docx",
        "C:evil.docx",
    ]:
        with pytest.raises(ValueError):
            cfg.safe_upload_path("s1", bad_name)

    for bad_session in ["", ".", "..", "../s1", "a/b", "a\\b", "/abs", "s\x001"]:
        with pytest.raises(ValueError):
            cfg.safe_upload_path(bad_session, "技术报告.docx")

    for safe_name in ["技术报告.docx", "技术报告...终版.docx", "report..v2.docx"]:
        safe = cfg.safe_upload_path("s1", safe_name)
        assert safe.is_relative_to(tmp_path / "uploads")
        assert safe.resolve().is_relative_to((tmp_path / "uploads").resolve())
        assert safe.name == safe_name

    # Symlink escape inside uploads directory must also be blocked
    uploads_dir = tmp_path / "uploads"
    uploads_dir.mkdir(parents=True, exist_ok=True)
    outside_dir = tmp_path / "outside"
    outside_dir.mkdir(parents=True, exist_ok=True)
    (uploads_dir / "sym_sess").symlink_to(outside_dir)
    with pytest.raises(ValueError):
        cfg.safe_upload_path("sym_sess", "escape.docx")


def test_schema_bootstrap_and_seed_idempotent(tmp_path):
    db = Database(tmp_path / "workbench.db")
    # Before init_schema(), connect() must not issue PRAGMA journal_mode = WAL per connection,
    # while still enforcing foreign_keys and the consistent 30_000 ms busy_timeout.
    with db.connect() as conn:
        assert conn.execute("PRAGMA foreign_keys").fetchone()[0] == 1
        assert conn.execute("PRAGMA busy_timeout").fetchone()[0] == 30000
        assert str(conn.execute("PRAGMA journal_mode").fetchone()[0]).lower() != "wal"

    db.init_schema()
    db.init_schema()
    with db.connect() as conn:
        assert conn.execute("PRAGMA foreign_keys").fetchone()[0] == 1
        assert conn.execute("PRAGMA busy_timeout").fetchone()[0] == 30000
        assert str(conn.execute("PRAGMA journal_mode").fetchone()[0]).lower() == "wal"

        tables = {
            r[0]
            for r in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table'"
            )
        }
        expected = {
            "lexicon_tags",
            "profile_lexicon_tags",
            "corpus_documents",
            "lexicon_terms",
            "term_collocations",
            "confusion_rules",
            "review_profiles",
            "desensitize_rules",
            "llm_endpoints",
            "review_sessions",
            "review_blocks",
            "review_issues",
            "review_edits",
            "feedback_events",
        }
        assert expected.issubset(tables)
        assert (
            conn.execute(
                "SELECT COUNT(*) FROM lexicon_tags WHERE id='global' AND is_builtin_global=1"
            ).fetchone()[0]
            == 1
        )
        assert (
            conn.execute(
                "SELECT COUNT(*) FROM review_profiles WHERE id='default' AND is_default=1"
            ).fetchone()[0]
            == 1
        )
        assert (
            conn.execute(
                "SELECT COUNT(*) FROM profile_lexicon_tags "
                "WHERE profile_id='default' AND tag_id='global' AND is_primary_write_target=1"
            ).fetchone()[0]
            == 1
        )

        # Verify 3 default active regex desensitize rules (IPv4, Email, CN mobile)
        rules = conn.execute(
            "SELECT id, match_type, pattern, category, is_active FROM desensitize_rules ORDER BY id"
        ).fetchall()
        assert len(rules) == 3
        assert all(r["match_type"] == "regex" and r["is_active"] == 1 for r in rules)
        by_cat = {r["category"]: r["pattern"] for r in rules}
        assert {"IP", "EMAIL", "PHONE"} == set(by_cat)
        assert re.search(by_cat["IP"], "主机10.20.30.40异常") is not None
        assert re.search(by_cat["EMAIL"], "联系ops@example.com处理") is not None
        assert re.search(by_cat["PHONE"], "电话13812345678确认") is not None

        # Regression: trailing ASCII sentence period must NOT suppress IPv4 or email redaction,
        # while multi-segment version strings and multi-level domains keep exact boundaries.
        ip_pat = by_cat["IP"]
        email_pat = by_cat["EMAIL"]
        assert re.findall(ip_pat, "Gateway is 10.20.30.40.") == ["10.20.30.40"]
        assert re.findall(ip_pat, "Gateway is 10.20.30.40. Next host 1.2.3.40.") == [
            "10.20.30.40",
            "1.2.3.40",
        ]
        assert re.findall(ip_pat, "Version 1.2.3.4.5 and invalid 1.2.3.400.") == []

        assert re.findall(email_pat, "Contact alice@corp.com.") == ["alice@corp.com"]
        assert re.findall(email_pat, "Email a@b.com.cn. CC ops@sub.example.org.") == [
            "a@b.com.cn",
            "ops@sub.example.org",
        ]
        assert re.findall(email_pat, "Ignore alice@corp.com-test and a@b.com.123.") == []


def test_builtin_ipv4_constant_and_legacy_db_upgrade_preserves_user_rules(tmp_path):
    from app.db.database import BUILTIN_IPV4_PATTERN
    from app.engine.desensitizer import Desensitizer

    db = Database(tmp_path / "legacy_workbench.db")
    db.init_schema()

    with db.connect() as conn:
        seeded = conn.execute(
            "SELECT pattern, category, is_active FROM desensitize_rules WHERE id='builtin_ipv4'"
        ).fetchone()
        assert seeded is not None
        assert seeded["pattern"] == BUILTIN_IPV4_PATTERN
        assert seeded["category"] == "IP"
        assert seeded["is_active"] == 1

        # Simulate an older DB storing a legacy IPv4 regex before upgrade
        legacy_pattern = r"\b(?:\d{1,3}\.){3}\d{1,3}\b"
        conn.execute(
            "UPDATE desensitize_rules SET pattern = ? WHERE id = 'builtin_ipv4'",
            (legacy_pattern,),
        )
        # Also add a user-defined custom IP regex rule
        conn.execute(
            """
            INSERT INTO desensitize_rules (id, name, match_type, pattern, category, is_active)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            ("custom_user_ip", "自定义内网段", "regex", r"10\.99\.\d+\.\d+", "IP", 1),
        )

    # Re-running init_schema() on upgrade MUST NOT overwrite user/legacy builtin_ipv4 or custom rules
    db.init_schema()
    with db.connect() as conn:
        rows = [
            dict(r)
            for r in conn.execute(
                "SELECT id, name, match_type, pattern, category, is_active "
                "FROM desensitize_rules ORDER BY id"
            ).fetchall()
        ]

    by_id = {r["id"]: r for r in rows}
    assert by_id["builtin_ipv4"]["pattern"] == legacy_pattern
    assert by_id["custom_user_ip"]["pattern"] == r"10\.99\.\d+\.\d+"

    # Even with the legacy DB regex untouched, Desensitizer skips 4-level section numbers
    # while masking real IPv4 addresses cleanly.
    ds = Desensitizer.from_dicts(rows).create_session()
    assert ds.mask_text("1.2.4.1 警示标识与个体防护类") == "1.2.4.1 警示标识与个体防护类"
    assert ds.mask_text("详见 1.8.4.3 相关规定") == "详见 1.8.4.3 相关规定"
    masked = ds.mask_text("服务器 IP 1.2.4.1 与 192.168.10.25 以及 10.99.1.5 连通")
    assert "1.2.4.1" not in masked and "192.168.10.25" not in masked and "10.99.1.5" not in masked
    assert ds.restore_text(masked) == "服务器 IP 1.2.4.1 与 192.168.10.25 以及 10.99.1.5 连通"

    # Disabling builtin_ipv4 must also survive re-running init_schema()
    with db.connect() as conn:
        conn.execute("UPDATE desensitize_rules SET is_active = 0 WHERE id = 'builtin_ipv4'")
    db.init_schema()
    with db.connect() as conn:
        row = conn.execute(
            "SELECT pattern, is_active FROM desensitize_rules WHERE id = 'builtin_ipv4'"
        ).fetchone()
    assert row is not None
    assert row["pattern"] == legacy_pattern
    assert row["is_active"] == 0


def test_schema_columns_constraints_and_feedback_fk(tmp_db):
    with tmp_db.connect() as conn:
        session_cols = {
            r["name"] for r in conn.execute("PRAGMA table_info(review_sessions)")
        }
        assert {
            "id",
            "title",
            "filename",
            "file_format",
            "source_path",
            "profile_id",
            "mode",
            "status",
            "has_tracked_changes",
            "warnings_json",
            "tables_json",
            "edit_cursor",
            "failed_chunks_json",
            "created_at",
            "updated_at",
        }.issubset(session_cols)

        edit_cols = {
            r["name"] for r in conn.execute("PRAGMA table_info(review_edits)")
        }
        assert {
            "op_id",
            "session_id",
            "seq_no",
            "block_id",
            "before_text",
            "after_text",
            "edit_start",
            "edit_end",
            "new_text",
            "before_protected_spans_json",
            "after_protected_spans_json",
            "issue_snapshots_before_json",
            "issue_snapshots_after_json",
            "trigger_issue_id",
            "created_at",
        }.issubset(edit_cols)

        indexes = {
            r[0]
            for r in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='index'"
            )
        }
        assert "idx_review_blocks_session_order" in indexes
        assert "idx_review_issues_session_block" in indexes

        # Unique constraints: lexicon_terms(tag_id, term) and corpus_documents(file_hash_sha256, tag_id)
        conn.execute(
            "INSERT INTO lexicon_terms (id, term, tag_id) VALUES ('t1', '逆变器', 'global')"
        )
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(
                "INSERT INTO lexicon_terms (id, term, tag_id) VALUES ('t2', '逆变器', 'global')"
            )

        conn.execute(
            "INSERT INTO corpus_documents (id, filename, file_hash_sha256, tag_id) "
            "VALUES ('d1', 'a.docx', 'abc123', 'global')"
        )
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(
                "INSERT INTO corpus_documents (id, filename, file_hash_sha256, tag_id) "
                "VALUES ('d2', 'b.docx', 'abc123', 'global')"
            )

        # Unique constraint: review_blocks(session_id, order_index)
        conn.execute(
            "INSERT INTO review_sessions (id, title, filename, file_format, source_path) "
            "VALUES ('s1', '测试', 'a.docx', 'docx', '/tmp/a.docx')"
        )
        conn.execute(
            "INSERT INTO review_blocks (session_id, block_id, block_type, order_index, original_text, text) "
            "VALUES ('s1', 'b1', 'paragraph', 0, '原文', '原文')"
        )
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(
                "INSERT INTO review_blocks (session_id, block_id, block_type, order_index, original_text, text) "
                "VALUES ('s1', 'b2', 'paragraph', 0, '重复序号', '重复序号')"
            )

        # feedback_events accepts arbitrary session_id/issue_id and survives session deletion
        conn.execute(
            "INSERT INTO feedback_events (id, session_id, issue_id, action, wrong_text, canonical_text, tag_id) "
            "VALUES ('fb1', 's1', 'arbitrary-i1', 'accepted', '组健', '组件', 'global')"
        )
        conn.execute("DELETE FROM review_sessions WHERE id='s1'")
        assert (
            conn.execute("SELECT COUNT(*) FROM review_blocks WHERE session_id='s1'").fetchone()[0]
            == 0
        )
        assert (
            conn.execute("SELECT COUNT(*) FROM feedback_events WHERE id='fb1'").fetchone()[0]
            == 1
        )

    # feedback_events enforces FK on tag_id
    with pytest.raises(sqlite3.IntegrityError):
        with tmp_db.connect() as conn:
            conn.execute(
                "INSERT INTO feedback_events (id, session_id, issue_id, action, wrong_text, canonical_text, tag_id) "
                "VALUES ('fb2', 's1', 'i1', 'accepted', 'a', 'b', 'nonexistent_tag')"
            )


def test_secret_box_roundtrip_permissions_and_masking(tmp_path):
    key_file = tmp_path / "secret.key"
    box = SecretBox(key_file)
    token = box.encrypt("sk-1234567890abcdef")
    assert token != "sk-1234567890abcdef"
    assert box.decrypt(token) == "sk-1234567890abcdef"
    assert (key_file.stat().st_mode & 0o777) == 0o600

    # Re-opening with existing key file decrypts previously encrypted token
    box2 = SecretBox(key_file)
    assert box2.decrypt(token) == "sk-1234567890abcdef"
    assert box2.encrypt("") == ""
    assert box2.decrypt("") == ""

    assert mask_api_key("sk-1234567890abcdef") == "sk-1***cdef"
    assert mask_api_key("short") == "****"
    assert mask_api_key("12345678") == "****"
    assert mask_api_key("") == ""


def test_domain_schemas_and_test_helpers():
    span = ProtectedSpan(start=0, end=5, kind="field")
    block = make_block("b1", "图 3-2 架构图", protected_spans=[span])
    assert isinstance(block, DocumentBlock)
    assert block.original_text == "图 3-2 架构图"
    assert block.protected_spans == [span]

    table = TableContainer(table_idx=0, rows=2, cols=3, cells=[{"row": 0, "col": 0}])
    parsed = ParsedDocument(file_format="docx", blocks=[block], tables=[table], char_count=len(block.text))
    assert parsed.file_format == "docx" and len(parsed.tables) == 1

    draft = DraftIssue(block_id="b1", start_offset=0, end_offset=2, original_text="组健", suggested_text="组件")
    assert draft.source == "lexicon" and draft.confidence == 0.8

    issue = make_issue("i1", "b1", 0, 2, 0, 2, "组健", "组件")
    assert isinstance(issue, ReviewIssue)
    assert issue.status == "pending"

    op = EditOperation(
        op_id="op1",
        block_id="b1",
        before_text="组健",
        after_text="组件",
        edit_start=0,
        edit_end=2,
        new_text="组件",
    )
    assert op.trigger_issue_id is None and op.session_id == ""

    status = RuntimeStatus()
    assert status.status == "ok" and status.version == "1.1.1"
    assert status.max_upload_bytes == 20 * 1024 * 1024
    assert status.libreoffice_available is False
    assert status.libreoffice_version is None


def test_libreoffice_config_defaults_validation_and_cli_env_flags(
    tmp_path, monkeypatch: pytest.MonkeyPatch
):
    from app.__main__ import parse_cli_args

    cfg = RuntimeConfig(data_dir=tmp_path)
    assert cfg.enable_libreoffice_preview is True
    assert cfg.libreoffice_bin is None
    assert cfg.libreoffice_timeout_sec == 60

    cfg_blank_bin = RuntimeConfig(data_dir=tmp_path, libreoffice_bin="   ")
    assert cfg_blank_bin.libreoffice_bin is None

    with pytest.raises(ValueError, match="libreoffice_timeout_sec"):
        RuntimeConfig(data_dir=tmp_path, libreoffice_timeout_sec=0)

    for key in (
        "WORKBENCH_DATA_DIR",
        "WORKBENCH_OFFLINE_ONLY",
        "WORKBENCH_LAN_LLM_ONLY",
        "WORKBENCH_MAX_UPLOAD_MB",
        "WORKBENCH_STATIC_DIR",
        "WORKBENCH_HOST",
        "WORKBENCH_PORT",
        "WORKBENCH_ENABLE_LIBREOFFICE_PREVIEW",
        "WORKBENCH_LIBREOFFICE_BIN",
        "WORKBENCH_LIBREOFFICE_TIMEOUT",
    ):
        monkeypatch.delenv(key, raising=False)

    cfg_default, _, _ = parse_cli_args([])
    assert cfg_default.enable_libreoffice_preview is True
    assert cfg_default.libreoffice_bin is None
    assert cfg_default.libreoffice_timeout_sec == 60

    # --no-libreoffice-preview CLI flag disables LibreOffice preview
    cfg_no_lo, _, _ = parse_cli_args(["--no-libreoffice-preview"])
    assert cfg_no_lo.enable_libreoffice_preview is False

    # Env vars configure binary, timeout, and disable flag
    monkeypatch.setenv("WORKBENCH_ENABLE_LIBREOFFICE_PREVIEW", "0")
    monkeypatch.setenv("WORKBENCH_LIBREOFFICE_BIN", "/opt/lo/bin/soffice")
    monkeypatch.setenv("WORKBENCH_LIBREOFFICE_TIMEOUT", "90")
    cfg_env, _, _ = parse_cli_args([])
    assert cfg_env.enable_libreoffice_preview is False
    assert cfg_env.libreoffice_bin == "/opt/lo/bin/soffice"
    assert cfg_env.libreoffice_timeout_sec == 90

    # CLI flags override env vars
    monkeypatch.setenv("WORKBENCH_ENABLE_LIBREOFFICE_PREVIEW", "1")
    cfg_cli, _, _ = parse_cli_args(
        [
            "--no-libreoffice-preview",
            "--libreoffice-bin",
            "/usr/local/bin/soffice",
            "--libreoffice-timeout",
            "45",
        ]
    )
    assert cfg_cli.enable_libreoffice_preview is False
    assert cfg_cli.libreoffice_bin == "/usr/local/bin/soffice"
    assert cfg_cli.libreoffice_timeout_sec == 45

    # Fail-fast on invalid boolean/integer env values and non-positive timeout
    monkeypatch.setenv("WORKBENCH_ENABLE_LIBREOFFICE_PREVIEW", "maybe")
    with pytest.raises(SystemExit) as exc_bool:
        parse_cli_args([])
    assert exc_bool.value.code == 2

    monkeypatch.setenv("WORKBENCH_ENABLE_LIBREOFFICE_PREVIEW", "1")
    monkeypatch.setenv("WORKBENCH_LIBREOFFICE_TIMEOUT", "abc")
    with pytest.raises(SystemExit) as exc_int:
        parse_cli_args([])
    assert exc_int.value.code == 2

    monkeypatch.setenv("WORKBENCH_LIBREOFFICE_TIMEOUT", "60")
    with pytest.raises(SystemExit) as exc_zero:
        parse_cli_args(["--libreoffice-timeout", "0"])
    assert exc_zero.value.code == 2


@pytest.mark.anyio
async def test_anyio_backend_fixture_works(anyio_backend):
    assert anyio_backend == "asyncio"
