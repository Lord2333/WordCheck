from __future__ import annotations

import io
import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from urllib.parse import unquote

import docx
import openpyxl
import pymupdf
import pytest
from app.__main__ import parse_cli_args
from app.config import RuntimeConfig
from app.engine.llm_reviewer import LlmReviewer
from app.main import create_app
from app.services.review_orchestrator import ReviewOrchestrator
from fastapi.testclient import TestClient
from tests.helpers import build_sample_docx

DOCX_MIME = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"


def _build_pdf_bytes(text: str) -> bytes:
    pdf_doc = pymupdf.open()
    page = pdf_doc.new_page()
    page.insert_text((72, 72), text)
    data = pdf_doc.tobytes()
    pdf_doc.close()
    return data


def _build_protected_docx(path: Path) -> Path:
    """Create a .docx with a Word field (producing a protected_span) alongside plain text."""
    doc = docx.Document()
    p = doc.add_paragraph("请参考 ")
    fld = docx.oxml.shared.OxmlElement("w:fldSimple")
    fld.set(docx.oxml.shared.qn("w:instr"), "REF _Ref123456 \\h")
    new_run = docx.oxml.shared.OxmlElement("w:r")
    text_el = docx.oxml.shared.OxmlElement("w:t")
    text_el.text = "表 1-1"
    new_run.append(text_el)
    fld.append(new_run)
    p._p.append(fld)
    p.add_run(" 的规范要求。")
    doc.save(str(path))
    return path


def _parse_sse_frames(raw_text: str) -> list[tuple[str, dict[str, Any]]]:
    frames: list[tuple[str, dict[str, Any]]] = []
    for block in raw_text.strip().split("\n\n"):
        if not block.strip():
            continue
        event_name = ""
        data_lines: list[str] = []
        for line in block.splitlines():
            if line.startswith("event:"):
                event_name = line.split(":", 1)[1].strip()
            elif line.startswith("data:"):
                data_lines.append(line.split(":", 1)[1].strip())
        if data_lines:
            frames.append((event_name, json.loads("\n".join(data_lines))))
    return frames


def test_health_and_end_to_end_upload_sse_edit_export(tmp_path: Path) -> None:
    client = TestClient(create_app(RuntimeConfig(data_dir=tmp_path)))
    health_resp = client.get("/api/v1/health")
    assert health_resp.status_code == 200
    health = health_resp.json()
    assert health["status"] == "ok"
    assert health["version"] == "1.0.0"
    assert health["offline_only"] is False
    assert health["lan_llm_only"] is False
    assert health["max_upload_bytes"] == 20 * 1024 * 1024

    docx_bytes = build_sample_docx(
        tmp_path / "r.docx",
        ["系统采用部暑方案，峰值 500Mpa。"],
    ).read_bytes()
    up = client.post(
        "/api/v1/sessions/upload",
        files={"file": ("测试报告.docx", docx_bytes, DOCX_MIME)},
    )
    assert up.status_code == 200
    sid = up.json()["id"]

    with client.stream(
        "POST",
        f"/api/v1/sessions/{sid}/review/stream",
        json={"profile_id": "default", "mode": "offline"},
    ) as resp:
        assert resp.status_code == 200
        assert "text/event-stream" in resp.headers.get("content-type", "")
        assert resp.headers.get("cache-control") == "no-cache"
        assert resp.headers.get("x-accel-buffering") == "no"
        body = "".join(resp.iter_text())
        assert "event: done" in body or '"type": "done"' in body
        frames = _parse_sse_frames(body)
        assert frames[-1][0] == "done"
        assert frames[-1][1]["type"] == "done"
        assert frames[-1][1]["status"] == "reviewed"

    detail = client.get(f"/api/v1/sessions/{sid}").json()
    assert len(detail["issues"]) >= 2

    # Empty POST body must succeed on accept
    first_issue_id = detail["issues"][0]["issue_id"]
    acc = client.post(f"/api/v1/sessions/{sid}/issues/{first_issue_id}/accept")
    assert acc.status_code == 200
    assert acc.json()["issue"]["status"] == "accepted"

    undone = client.post(f"/api/v1/sessions/{sid}/undo")
    assert undone.status_code == 200
    assert undone.json()["applied"] is True

    redone = client.post(f"/api/v1/sessions/{sid}/redo")
    assert redone.status_code == 200
    assert redone.json()["applied"] is True

    for mode in (
        "modified_docx",
        "commented_edited_docx",
        "commented_original_docx",
        "summary_xlsx",
        "summary_md",
    ):
        exp = client.get(f"/api/v1/sessions/{sid}/export", params={"mode": mode})
        assert exp.status_code == 200 and len(exp.content) > 0
        cd = exp.headers.get("content-disposition", "")
        assert "attachment;" in cd
        assert "filename*=UTF-8''" in cd
        encoded_part = cd.split("filename*=UTF-8''", 1)[1]
        decoded_name = unquote(encoded_part)
        assert "测试报告" in decoded_name
        if mode.endswith("_docx"):
            opened = docx.Document(io.BytesIO(exp.content))
            assert len(opened.paragraphs) >= 1
        elif mode == "summary_xlsx":
            wb = openpyxl.load_workbook(io.BytesIO(exp.content))
            assert len(wb.sheetnames) >= 1
        elif mode == "summary_md":
            assert "测试报告" in exp.content.decode("utf-8")


def test_offline_only_lockout_and_api_key_masking(tmp_path: Path) -> None:
    app = create_app(RuntimeConfig(data_dir=tmp_path, offline_only=True))
    client = TestClient(app)

    health = client.get("/api/v1/health").json()
    assert health["offline_only"] is True

    create_resp = client.post(
        "/api/v1/settings/endpoints",
        json={
            "name": "openai",
            "base_url": "https://api.openai.com/v1",
            "api_key": "sk-secret9999",
            "model": "gpt-4o-mini",
            "is_default": True,
        },
    )
    assert create_resp.status_code == 200
    ep = create_resp.json()
    assert "sk-secret9999" not in json.dumps(ep)
    assert "api_key" not in ep
    assert "api_key_encrypted" not in ep
    assert ep["api_key_masked"].endswith("9999")
    assert ep["is_default"] is True

    # GET list never leaks raw key or ciphertext
    listed = client.get("/api/v1/settings/endpoints")
    assert listed.status_code == 200
    assert "sk-secret9999" not in listed.text
    assert listed.json()[0]["api_key_masked"] == ep["api_key_masked"]

    # PUT omitting api_key preserves existing encrypted key
    upd = client.put(
        f"/api/v1/settings/endpoints/{ep['id']}",
        json={"name": "openai-renamed", "model": "gpt-4o"},
    )
    assert upd.status_code == 200
    assert upd.json()["name"] == "openai-renamed"
    assert upd.json()["api_key_masked"] == ep["api_key_masked"]
    assert "sk-secret9999" not in upd.text

    # PUT with empty string api_key also preserves existing key
    upd_empty = client.put(
        f"/api/v1/settings/endpoints/{ep['id']}",
        json={"api_key": ""},
    )
    assert upd_empty.status_code == 200
    assert upd_empty.json()["api_key_masked"] == ep["api_key_masked"]

    # PUT with new api_key updates masked value
    upd_key = client.put(
        f"/api/v1/settings/endpoints/{ep['id']}",
        json={"api_key": "sk-newkey8888"},
    )
    assert upd_key.status_code == 200
    assert "sk-newkey8888" not in upd_key.text
    assert upd_key.json()["api_key_masked"].endswith("8888")

    # Offline-only hard lockout: /test returns 403
    assert client.post(f"/api/v1/settings/endpoints/{ep['id']}/test").status_code == 403

    # Upload a session and verify hybrid stream returns HTTP 403 (pre-flight), while offline works
    up = client.post(
        "/api/v1/sessions/upload",
        files={"file": ("note.txt", "系统采用部暑方案。".encode(), "text/plain")},
    )
    assert up.status_code == 200
    sid = up.json()["id"]

    hybrid_resp = client.post(
        f"/api/v1/sessions/{sid}/review/stream",
        json={"profile_id": "default", "mode": "hybrid", "endpoint_id": ep["id"]},
    )
    assert hybrid_resp.status_code == 403

    with client.stream(
        "POST",
        f"/api/v1/sessions/{sid}/review/stream",
        json={"profile_id": "default", "mode": "offline"},
    ) as offline_resp:
        assert offline_resp.status_code == 200
        frames = _parse_sse_frames("".join(offline_resp.iter_text()))
        assert frames[-1][0] == "done"

    # Delete endpoint and confirm 404 on subsequent test
    del_resp = client.delete(f"/api/v1/settings/endpoints/{ep['id']}")
    assert del_resp.status_code == 200
    assert client.post(f"/api/v1/settings/endpoints/{ep['id']}/test").status_code == 404


def test_lan_llm_only_policy_blocks_public_and_allows_loopback(tmp_path: Path) -> None:
    app = create_app(RuntimeConfig(data_dir=tmp_path, lan_llm_only=True))

    class _FakeCompletions:
        async def create(self, **kwargs: Any) -> Any:
            return SimpleNamespace(
                choices=[SimpleNamespace(message=SimpleNamespace(content="pong"))]
            )

    class _FakeClient:
        chat = SimpleNamespace(completions=_FakeCompletions())

    app.state.llm_client_factory = lambda _ep: _FakeClient()
    client = TestClient(app)

    health = client.get("/api/v1/health").json()
    assert health["lan_llm_only"] is True

    public_ep = client.post(
        "/api/v1/settings/endpoints",
        json={
            "name": "public-ip",
            "base_url": "http://8.8.8.8:8000/v1",
            "api_key": "sk-pub123456",
            "model": "gpt-4o-mini",
        },
    ).json()
    metadata_ep = client.post(
        "/api/v1/settings/endpoints",
        json={
            "name": "metadata",
            "base_url": "http://169.254.169.254/v1",
            "api_key": "",
            "model": "local",
        },
    ).json()
    local_ep = client.post(
        "/api/v1/settings/endpoints",
        json={
            "name": "ollama-local",
            "base_url": "http://127.0.0.1:11434/v1",
            "api_key": "",
            "model": "qwen2.5:14b",
        },
    ).json()

    assert client.post(f"/api/v1/settings/endpoints/{public_ep['id']}/test").status_code == 403
    assert client.post(f"/api/v1/settings/endpoints/{metadata_ep['id']}/test").status_code == 403

    ok_test = client.post(f"/api/v1/settings/endpoints/{local_ep['id']}/test")
    assert ok_test.status_code == 200
    assert ok_test.json()["ok"] is True
    assert ok_test.json()["reply_preview"] == "pong"

    # Pre-flight LAN check on hybrid SSE review stream
    up = client.post(
        "/api/v1/sessions/upload",
        files={"file": ("lan.txt", "测试内容。".encode(), "text/plain")},
    )
    sid = up.json()["id"]
    blocked_stream = client.post(
        f"/api/v1/sessions/{sid}/review/stream",
        json={"profile_id": "default", "mode": "hybrid", "endpoint_id": public_ep["id"]},
    )
    assert blocked_stream.status_code == 403


def test_corpus_profiles_and_desensitize_live_test_api(tmp_path: Path) -> None:
    app = create_app(RuntimeConfig(data_dir=tmp_path, max_upload_bytes=1024 * 1024))
    client = TestClient(app)

    # 1. Tags CRUD
    tags_initial = client.get("/api/v1/corpus/tags").json()
    assert any(t["id"] == "global" for t in tags_initial)

    tag_resp = client.post(
        "/api/v1/corpus/tags",
        json={"name": "通信组", "description": "无线与核心网项目"},
    )
    assert tag_resp.status_code == 200
    tag = tag_resp.json()
    assert tag["name"] == "通信组"

    # Cannot delete builtin global tag
    assert client.delete("/api/v1/corpus/tags/global").status_code == 400

    # 2. Corpus ingest (single + multi + size limit 413)
    corpus_text = (
        "毫米波相控阵天线在波束赋形测试中表现稳定。"
        "毫米波相控阵天线与波束赋形算法协同提升增益。"
        "毫米波相控阵天线支持波束赋形快速切换。"
    ).encode()
    ing = client.post(
        "/api/v1/corpus/ingest",
        data={"tag_id": tag["id"], "min_freq": "2"},
        files={"file": ("历史报告A.txt", corpus_text, "text/plain")},
    )
    assert ing.status_code == 200
    ing_data = ing.json()
    assert ing_data["ingested_count"] == 1
    assert ing_data["duplicate_count"] == 0
    assert len(ing_data["results"]) == 1

    # Duplicate + new file via multi-file "files" field
    ing_multi = client.post(
        "/api/v1/corpus/ingest",
        data={"tag_id": tag["id"]},
        files=[
            ("files", ("历史报告A.txt", corpus_text, "text/plain")),
            (
                "files",
                (
                    "历史报告B.md",
                    "# 测试\n相控阵天线完成校准。相控阵天线通过验收。".encode(),
                    "text/markdown",
                ),
            ),
        ],
    )
    assert ing_multi.status_code == 200
    assert ing_multi.json()["duplicate_count"] == 1
    assert ing_multi.json()["ingested_count"] == 1

    # Oversize corpus ingest -> 413
    too_big = client.post(
        "/api/v1/corpus/ingest",
        data={"tag_id": tag["id"]},
        files={"file": ("huge.txt", b"a" * (1024 * 1024 + 10), "text/plain")},
    )
    assert too_big.status_code == 413

    docs = client.get("/api/v1/corpus/documents", params={"tag_id": tag["id"]}).json()
    assert len(docs) == 2

    # 3. Terms, Confusions, Collocations CRUD + Import/Export
    term = client.post(
        "/api/v1/corpus/terms",
        json={"term": "波束赋形", "term_type": "manual_standard", "tag_id": tag["id"], "note": "标准词"},
    ).json()
    assert term["term"] == "波束赋形"
    listed_terms = client.get("/api/v1/corpus/terms", params={"tag_id": tag["id"], "q": "波束"}).json()
    assert any(t["id"] == term["id"] for t in listed_terms)

    conf = client.post(
        "/api/v1/corpus/confusions",
        json={
            "wrong_text": "波束赋值",
            "canonical_text": "波束赋形",
            "rule_kind": "typo",
            "tag_id": tag["id"],
            "severity": "error",
        },
    ).json()
    assert conf["wrong_text"] == "波束赋值"
    listed_confs = client.get("/api/v1/corpus/confusions", params={"tag_id": tag["id"]}).json()
    assert any(c["id"] == conf["id"] for c in listed_confs)

    collocs = client.get("/api/v1/corpus/collocations", params={"tag_id": tag["id"]})
    assert collocs.status_code == 200
    assert isinstance(collocs.json(), list)

    exp_terms_json = client.get(
        "/api/v1/corpus/export",
        params={"kind": "terms", "format": "json", "tag_id": tag["id"]},
    )
    assert exp_terms_json.status_code == 200
    assert "波束赋形" in exp_terms_json.text

    exp_confs_csv = client.get(
        "/api/v1/corpus/export",
        params={"kind": "confusions", "format": "csv", "tag_id": tag["id"]},
    )
    assert exp_confs_csv.status_code == 200
    assert "波束赋值" in exp_confs_csv.text

    imp_json = client.post(
        "/api/v1/corpus/import",
        json={
            "kind": "terms",
            "format": "json",
            "tag_id": "global",
            "content": json.dumps([{"term": "毫米波雷达", "term_type": "manual_standard"}]),
        },
    )
    assert imp_json.status_code == 200
    assert imp_json.json()["imported_count"] == 1

    imp_csv_file = client.post(
        "/api/v1/corpus/import",
        data={"kind": "confusions", "format": "csv", "tag_id": "global"},
        files={
            "file": (
                "confusions.csv",
                "wrong_text,canonical_text,rule_kind,severity\n部暑,部署,typo,error\n".encode(),
                "text/csv",
            )
        },
    )
    assert imp_csv_file.status_code == 200
    assert imp_csv_file.json()["imported_count"] == 1

    assert client.delete(f"/api/v1/corpus/terms/{term['id']}").status_code == 200
    assert client.delete(f"/api/v1/corpus/confusions/{conf['id']}").status_code == 200

    # 4. Profiles CRUD (M:N tag binding)
    prof = client.post(
        "/api/v1/profiles",
        json={
            "name": "验收报告",
            "description": "通信验收",
            "tag_ids": ["global", tag["id"]],
            "primary_tag_id": tag["id"],
        },
    ).json()
    assert set(prof["tag_ids"]) == {"global", tag["id"]}
    assert prof["primary_tag_id"] == tag["id"]

    prof_get = client.get(f"/api/v1/profiles/{prof['id']}")
    assert prof_get.status_code == 200
    assert prof_get.json()["name"] == "验收报告"

    prof_upd = client.put(
        f"/api/v1/profiles/{prof['id']}",
        json={
            "description": "更新描述",
            "enabled_rules": {"unit_casing": False},
            "llm_checklist": ["核对指标口径"],
        },
    )
    assert prof_upd.status_code == 200
    assert prof_upd.json()["description"] == "更新描述"
    assert prof_upd.json()["enabled_rules"]["unit_casing"] is False
    assert prof_upd.json()["llm_checklist"] == ["核对指标口径"]

    assert client.get("/api/v1/profiles/nonexistent").status_code == 404
    assert client.delete("/api/v1/profiles/default").status_code == 400
    assert client.delete(f"/api/v1/profiles/{prof['id']}").status_code == 200
    assert client.delete(f"/api/v1/corpus/tags/{tag['id']}").status_code == 200

    # 5. Desensitize rules CRUD + Live test
    rules_before = client.get("/api/v1/desensitize-rules").json()
    assert len(rules_before) >= 3  # builtin ipv4/email/cn_mobile

    created_rule = client.post(
        "/api/v1/desensitize-rules",
        json={
            "name": "客户",
            "match_type": "exact",
            "pattern": "华星光电",
            "category": "CLIENT",
        },
    ).json()
    assert created_rule["pattern"] == "华星光电"

    res = client.post(
        "/api/v1/desensitize-rules/test",
        json={"text": "客户华星光电反馈正常"},
    ).json()
    assert "华星光电" not in res["masked_text"]
    assert res["restored_text"] == "客户华星光电反馈正常"
    assert res["total_hits"] == 1
    assert len(res["mappings"]) == 1

    # Partial PUT toggle is_active=False
    toggled = client.put(
        f"/api/v1/desensitize-rules/{created_rule['id']}",
        json={"is_active": False},
    )
    assert toggled.status_code == 200
    assert toggled.json()["is_active"] is False

    res_inactive = client.post(
        "/api/v1/desensitize-rules/test",
        json={"text": "客户华星光电反馈正常"},
    ).json()
    assert res_inactive["masked_text"] == "客户华星光电反馈正常"
    assert res_inactive["total_hits"] == 0

    # Invalid regex -> 400; missing rule PUT -> 404
    assert (
        client.post(
            "/api/v1/desensitize-rules",
            json={"name": "bad", "match_type": "regex", "pattern": "[unclosed"},
        ).status_code
        == 400
    )
    assert (
        client.put("/api/v1/desensitize-rules/does_not_exist", json={"is_active": False}).status_code
        == 404
    )
    assert client.delete(f"/api/v1/desensitize-rules/{created_rule['id']}").status_code == 200


def test_session_edit_recheck_actions_and_error_status_codes(tmp_path: Path) -> None:
    app = create_app(RuntimeConfig(data_dir=tmp_path, max_upload_bytes=200 * 1024))
    client = TestClient(app)

    # 413 upload too large
    big_resp = client.post(
        "/api/v1/sessions/upload",
        files={"file": ("big.txt", b"x" * (200 * 1024 + 1), "text/plain")},
    )
    assert big_resp.status_code == 413

    # 400 unsupported file format
    bad_fmt = client.post(
        "/api/v1/sessions/upload",
        files={"file": ("archive.zip", b"PK\x03\x04", "application/zip")},
    )
    assert bad_fmt.status_code == 400

    # 400 filename path traversal
    bad_name = client.post(
        "/api/v1/sessions/upload",
        files={"file": ("../escape.txt", b"hello", "text/plain")},
    )
    assert bad_name.status_code == 400

    # 404 unknown session / cancel
    assert client.get("/api/v1/sessions/sess_missing").status_code == 404
    assert client.post("/api/v1/sessions/sess_missing/review/cancel").status_code == 404

    # Create a text session with multiple issues
    content = "系统采用部暑方案，核心组健峰值 500Mpa，联系邮箱 ops@example.com。".encode()
    up = client.post(
        "/api/v1/sessions/upload",
        files={"file": ("方案.txt", content, "text/plain")},
    )
    assert up.status_code == 200
    sid = up.json()["id"]

    # Sessions list contains our session
    sessions_list = client.get("/api/v1/sessions").json()
    assert any(s["id"] == sid for s in sessions_list)

    # Desensitize preview detects email
    preview = client.post(f"/api/v1/sessions/{sid}/desensitize-preview")
    assert preview.status_code == 200
    assert preview.json()["total_hits"] >= 1
    assert "ops@example.com" not in preview.json()["items"][0]["masked_text"]

    # Cancel when idle returns 200 cancelled=False
    cancel_idle = client.post(f"/api/v1/sessions/{sid}/review/cancel")
    assert cancel_idle.status_code == 200
    assert cancel_idle.json()["cancelled"] is False

    # Run offline review
    with client.stream(
        "POST",
        f"/api/v1/sessions/{sid}/review/stream",
        json={"mode": "offline"},
    ) as stream_resp:
        assert stream_resp.status_code == 200
        _ = "".join(stream_resp.iter_text())

    detail = client.get(f"/api/v1/sessions/{sid}").json()
    issues = detail["issues"]
    assert len(issues) >= 3

    # Empty POST on ignore & whitelist
    ign = client.post(f"/api/v1/sessions/{sid}/issues/{issues[0]['issue_id']}/ignore")
    assert ign.status_code == 200
    assert ign.json()["issue"]["status"] == "ignored"

    wl = client.post(f"/api/v1/sessions/{sid}/issues/{issues[1]['issue_id']}/whitelist")
    assert wl.status_code == 200
    assert wl.json()["issue"]["status"] == "ignored"
    assert wl.json()["feedback"]["whitelisted_term"]["term_type"] == "whitelist"

    # Empty POST on batch-accept
    batch = client.post(f"/api/v1/sessions/{sid}/issues/batch-accept")
    assert batch.status_code == 200
    assert batch.json()["accepted_count"] >= 1

    # PATCH block manual edit + recheck
    blk_id = detail["blocks"][0]["block_id"]
    patched = client.patch(
        f"/api/v1/sessions/{sid}/blocks/{blk_id}",
        json={"text": "系统采用部暑方案，频率 100Mhz。"},
    )
    assert patched.status_code == 200
    assert patched.json()["changed"] is True

    recheck = client.post(f"/api/v1/sessions/{sid}/blocks/{blk_id}/recheck")
    assert recheck.status_code == 200
    assert len(recheck.json()["block_issues"]) >= 1

    # 400 exporting docx mode for .txt session & unknown export mode
    assert client.get(f"/api/v1/sessions/{sid}/export", params={"mode": "modified_docx"}).status_code == 400
    assert client.get(f"/api/v1/sessions/{sid}/export", params={"mode": "unknown_mode"}).status_code == 400
    assert client.get(f"/api/v1/sessions/{sid}/export", params={"mode": "modified_text"}).status_code == 200

    # 404 unknown issue & block
    assert client.post(f"/api/v1/sessions/{sid}/issues/iss_nope/accept").status_code == 404
    assert client.patch(f"/api/v1/sessions/{sid}/blocks/blk_nope", json={"text": "x"}).status_code == 404

    # 409 editing read-only PDF block
    pdf_up = client.post(
        "/api/v1/sessions/upload",
        files={"file": ("readonly.pdf", _build_pdf_bytes("Test PDF page 1"), "application/pdf")},
    )
    assert pdf_up.status_code == 200
    pdf_sid = pdf_up.json()["id"]
    pdf_detail = client.get(f"/api/v1/sessions/{pdf_sid}").json()
    pdf_blk_id = pdf_detail["blocks"][0]["block_id"]
    pdf_patch = client.patch(
        f"/api/v1/sessions/{pdf_sid}/blocks/{pdf_blk_id}",
        json={"text": "Modified PDF"},
    )
    assert pdf_patch.status_code == 409

    # 409 editing protected_span inside .docx block
    prot_docx = _build_protected_docx(tmp_path / "prot.docx").read_bytes()
    prot_up = client.post(
        "/api/v1/sessions/upload",
        files={"file": ("prot.docx", prot_docx, DOCX_MIME)},
    )
    assert prot_up.status_code == 200
    prot_sid = prot_up.json()["id"]
    prot_detail = client.get(f"/api/v1/sessions/{prot_sid}").json()
    prot_blk = prot_detail["blocks"][0]
    assert len(prot_blk["protected_spans"]) >= 1
    prot_patch = client.patch(
        f"/api/v1/sessions/{prot_sid}/blocks/{prot_blk['block_id']}",
        json={"text": prot_blk["text"].replace("表 1-1", "表 9-9")},
    )
    assert prot_patch.status_code == 409


def test_hybrid_sse_stream_and_failed_chunk_retry(tmp_path: Path) -> None:
    config = RuntimeConfig(data_dir=tmp_path)
    app = create_app(config)

    call_count = {"n": 0}

    class _FlakyCompletions:
        async def create(self, **kwargs: Any) -> Any:
            call_count["n"] += 1
            if call_count["n"] == 1:
                raise RuntimeError("transient upstream timeout")
            payload = [
                {
                    "block_id": "b0",
                    "original_text": "吞吐量达到",
                    "suggested_text": "实测吞吐量达到",
                    "category": "style",
                    "severity": "info",
                    "reason": "建议补充限定词",
                }
            ]
            return SimpleNamespace(
                choices=[
                    SimpleNamespace(
                        message=SimpleNamespace(content=json.dumps(payload, ensure_ascii=False))
                    )
                ]
            )

    class _FlakyClient:
        chat = SimpleNamespace(completions=_FlakyCompletions())

    app.state.review_orchestrator = ReviewOrchestrator(
        app.state.db,
        config,
        llm_reviewer_factory=lambda cfg: LlmReviewer(
            cfg, client_factory=lambda _ep: _FlakyClient(), max_retries=0
        ),
    )
    client = TestClient(app)

    up = client.post(
        "/api/v1/sessions/upload",
        files={"file": ("hybrid.txt", "系统吞吐量达到 1000 QPS。".encode(), "text/plain")},
    )
    sid = up.json()["id"]

    # Missing endpoint -> pre-flight 404 before streaming
    missing_ep_resp = client.post(
        f"/api/v1/sessions/{sid}/review/stream",
        json={"mode": "hybrid"},
    )
    assert missing_ep_resp.status_code == 404

    # Offline retry_chunk_indices -> pre-flight 400
    bad_retry = client.post(
        f"/api/v1/sessions/{sid}/review/stream",
        json={"mode": "offline", "retry_chunk_indices": [0]},
    )
    assert bad_retry.status_code == 400

    ep = client.post(
        "/api/v1/settings/endpoints",
        json={
            "name": "local-mock",
            "base_url": "http://127.0.0.1:11434/v1",
            "api_key": "",
            "model": "mock-model",
        },
    ).json()

    # First hybrid run fails chunk 0
    with client.stream(
        "POST",
        f"/api/v1/sessions/{sid}/review/stream",
        json={"mode": "hybrid", "endpoint_id": ep["id"]},
    ) as resp1:
        assert resp1.status_code == 200
        frames1 = _parse_sse_frames("".join(resp1.iter_text()))
        assert any(name == "chunk_error" for name, _ in frames1)
        assert frames1[-1][1]["status"] == "partial_failed"
        assert len(frames1[-1][1]["failed_chunks"]) == 1

    # Targeted retry of chunk 0 succeeds
    with client.stream(
        "POST",
        f"/api/v1/sessions/{sid}/review/stream",
        json={"mode": "hybrid", "endpoint_id": ep["id"], "retry_chunk_indices": [0]},
    ) as resp2:
        assert resp2.status_code == 200
        frames2 = _parse_sse_frames("".join(resp2.iter_text()))
        assert frames2[-1][0] == "done"
        assert frames2[-1][1]["status"] == "reviewed"
        assert frames2[-1][1]["failed_chunks"] == []

    detail = client.get(f"/api/v1/sessions/{sid}").json()
    assert any(i["source"] == "llm" for i in detail["issues"])


def test_static_spa_hosting_and_path_traversal_guard(tmp_path: Path) -> None:
    static_dir = tmp_path / "dist"
    (static_dir / "assets").mkdir(parents=True)
    (static_dir / "index.html").write_text("<!doctype html><html><body>SPA_ROOT</body></html>", encoding="utf-8")
    (static_dir / "assets" / "app.js").write_text("console.log('ok');", encoding="utf-8")

    secret_outside = tmp_path / "outside_secret.txt"
    secret_outside.write_text("TOP_SECRET_DATA", encoding="utf-8")
    escape_link = static_dir / "escape.txt"
    escape_link.symlink_to(secret_outside)

    client = TestClient(create_app(RuntimeConfig(data_dir=tmp_path / "data", static_dir=static_dir)))

    root_resp = client.get("/")
    assert root_resp.status_code == 200
    assert "SPA_ROOT" in root_resp.text

    asset_resp = client.get("/assets/app.js")
    assert asset_resp.status_code == 200
    assert "console.log('ok');" in asset_resp.text

    # Non-/api/ client route falls back to SPA index.html
    spa_route = client.get("/corpus/manage")
    assert spa_route.status_code == 200
    assert "SPA_ROOT" in spa_route.text

    # Unknown /api/* route MUST return 404 JSON across all HTTP methods, never SPA HTML or 405
    api_404 = client.get("/api/v1/nonexistent-endpoint")
    assert api_404.status_code == 404
    assert "SPA_ROOT" not in api_404.text

    api_bare_404 = client.get("/api/unknown")
    assert api_bare_404.status_code == 404
    assert "SPA_ROOT" not in api_bare_404.text

    for method in ("POST", "PUT", "PATCH", "DELETE"):
        unknown_api = client.request(method, "/api/v1/nonexistent")
        assert unknown_api.status_code == 404, f"{method} /api/v1/nonexistent returned {unknown_api.status_code}"
        assert "SPA_ROOT" not in unknown_api.text

    unknown_bare_post = client.post("/api")
    assert unknown_bare_post.status_code == 404

    # Valid /api/* route called with wrong HTTP method still returns 405 Method Not Allowed
    wrong_method = client.delete("/api/v1/health")
    assert wrong_method.status_code == 405

    # Path traversal and symlink escape attempts must return 404
    trav1 = client.get("/%2e%2e/outside_secret.txt")
    assert trav1.status_code == 404
    assert "TOP_SECRET_DATA" not in trav1.text

    trav2 = client.get("/escape.txt")
    assert trav2.status_code == 404
    assert "TOP_SECRET_DATA" not in trav2.text


def test_cli_argument_and_env_parsing(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    for key in (
        "WORKBENCH_DATA_DIR",
        "WORKBENCH_OFFLINE_ONLY",
        "WORKBENCH_LAN_LLM_ONLY",
        "WORKBENCH_MAX_UPLOAD_MB",
        "WORKBENCH_STATIC_DIR",
        "WORKBENCH_HOST",
        "WORKBENCH_PORT",
    ):
        monkeypatch.delenv(key, raising=False)

    cfg, host, port = parse_cli_args([])
    assert host == "127.0.0.1"
    assert port == 8000
    assert cfg.data_dir == Path("./data")
    assert cfg.offline_only is False
    assert cfg.lan_llm_only is False
    assert cfg.max_upload_bytes == 20 * 1024 * 1024
    assert cfg.static_dir is None

    monkeypatch.setenv("WORKBENCH_DATA_DIR", str(tmp_path / "env_data"))
    monkeypatch.setenv("WORKBENCH_OFFLINE_ONLY", "true")
    monkeypatch.setenv("WORKBENCH_LAN_LLM_ONLY", "1")
    monkeypatch.setenv("WORKBENCH_MAX_UPLOAD_MB", "35")

    cfg_env, host_env, port_env = parse_cli_args(["--host", "0.0.0.0", "--port", "9090"])
    assert host_env == "0.0.0.0"
    assert port_env == 9090
    assert cfg_env.data_dir == tmp_path / "env_data"
    assert cfg_env.offline_only is True
    assert cfg_env.lan_llm_only is True
    assert cfg_env.max_upload_bytes == 35 * 1024 * 1024

    cfg_cli, _, _ = parse_cli_args(
        [
            "--data-dir",
            str(tmp_path / "cli_data"),
            "--max-upload-mb",
            "10",
            "--static-dir",
            str(tmp_path / "dist"),
        ]
    )
    assert cfg_cli.data_dir == tmp_path / "cli_data"
    assert cfg_cli.max_upload_bytes == 10 * 1024 * 1024
    assert cfg_cli.static_dir == tmp_path / "dist"

    # Security boolean env flags must fail fast on invalid values instead of failing open
    monkeypatch.setenv("WORKBENCH_OFFLINE_ONLY", "enabled")
    with pytest.raises(SystemExit) as exc_offline:
        parse_cli_args([])
    assert exc_offline.value.code == 2

    monkeypatch.setenv("WORKBENCH_OFFLINE_ONLY", "false")
    monkeypatch.setenv("WORKBENCH_LAN_LLM_ONLY", "ture")
    with pytest.raises(SystemExit) as exc_lan:
        parse_cli_args([])
    assert exc_lan.value.code == 2


def test_optional_empty_json_bodies_and_extra_edge_cases(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.documents.docx_writer import ProtectedSpanEditError

    static_dir = tmp_path / "dist"
    static_dir.mkdir(parents=True)
    (static_dir / "index.html").write_text("<html>SPA</html>", encoding="utf-8")

    app = create_app(RuntimeConfig(data_dir=tmp_path / "data", static_dir=static_dir))
    client = TestClient(app)

    # Double-slash //api/v1/missing must still return 404 JSON, never SPA HTML
    dbl_api = client.get("http://testserver//api/v1/missing")
    assert dbl_api.status_code == 404
    assert "SPA" not in dbl_api.text

    # ProtectedSpanEditError maps to 409 via real export endpoint
    def _boom_export(*_args: Any, **_kwargs: Any) -> Any:
        raise ProtectedSpanEditError("Simulated protected XML span violation")

    monkeypatch.setattr(app.state.session_service, "export_session", _boom_export)
    prot_err = client.get("/api/v1/sessions/any_sid/export", params={"mode": "modified_docx"})
    assert prot_err.status_code == 409
    assert "protected" in prot_err.json()["detail"].lower()
    monkeypatch.undo()

    # Invalid endpoint URL / empty model -> 400
    assert (
        client.post(
            "/api/v1/settings/endpoints",
            json={"name": "bad", "base_url": "ftp://example.com", "model": "m"},
        ).status_code
        == 400
    )
    assert (
        client.post(
            "/api/v1/settings/endpoints",
            json={"name": "bad", "base_url": "https://api.example.com/v1", "model": "   "},
        ).status_code
        == 400
    )

    # Empty POST body WITH Content-Type: application/json header on stream & action endpoints
    up = client.post(
        "/api/v1/sessions/upload",
        files={
            "file": (
                "edge.txt",
                "系统采用部暑方案，核心组健峰值 500Mpa，响应 100Mhz。".encode(),
                "text/plain",
            )
        },
    )
    assert up.status_code == 200
    sid = up.json()["id"]

    # Pre-flight 404 on unknown profile_id
    bad_prof = client.post(
        f"/api/v1/sessions/{sid}/review/stream",
        json={"profile_id": "nonexistent_profile", "mode": "offline"},
    )
    assert bad_prof.status_code == 404

    json_ct_headers = {"Content-Type": "application/json"}
    with client.stream(
        "POST",
        f"/api/v1/sessions/{sid}/review/stream",
        headers=json_ct_headers,
    ) as stream_resp:
        assert stream_resp.status_code == 200
        frames = _parse_sse_frames("".join(stream_resp.iter_text()))
        assert frames[-1][0] == "done"

    issues = client.get(f"/api/v1/sessions/{sid}").json()["issues"]
    assert len(issues) >= 4

    assert (
        client.post(
            f"/api/v1/sessions/{sid}/issues/{issues[0]['issue_id']}/accept",
            headers=json_ct_headers,
        ).status_code
        == 200
    )
    assert (
        client.post(
            f"/api/v1/sessions/{sid}/issues/{issues[1]['issue_id']}/ignore",
            headers=json_ct_headers,
        ).status_code
        == 200
    )
    assert (
        client.post(
            f"/api/v1/sessions/{sid}/issues/{issues[2]['issue_id']}/whitelist",
            headers=json_ct_headers,
        ).status_code
        == 200
    )
    assert (
        client.post(
            f"/api/v1/sessions/{sid}/issues/batch-accept",
            headers=json_ct_headers,
        ).status_code
        == 200
    )


def test_malformed_docx_and_corrupted_encrypted_pdf_uploads_return_http_400(
    tmp_path: Path,
) -> None:
    import io
    import zipfile

    import pymupdf

    app = create_app(RuntimeConfig(data_dir=tmp_path / "data"))
    client = TestClient(app)

    # Build a valid ZIP missing word/document.xml
    zip_buf = io.BytesIO()
    with zipfile.ZipFile(zip_buf, "w") as zf:
        zf.writestr("hello.txt", "no word/document.xml here")
    zip_missing_doc_xml = zip_buf.getvalue()

    # Build a valid ZIP with malformed XML in word/document.xml
    bad_xml_buf = io.BytesIO()
    with zipfile.ZipFile(bad_xml_buf, "w") as zf:
        zf.writestr("word/document.xml", "<w:document><unclosed")
    bad_xml_docx = bad_xml_buf.getvalue()

    # Build a password-protected PDF
    enc_pdf_path = tmp_path / "enc.pdf"
    doc = pymupdf.open()
    page = doc.new_page()
    page.insert_text((72, 72), "Encrypted report")
    doc.save(
        str(enc_pdf_path),
        encryption=pymupdf.PDF_ENCRYPT_AES_256,
        user_pw="secret",
        owner_pw="owner",
    )
    doc.close()
    encrypted_pdf_bytes = enc_pdf_path.read_bytes()

    invalid_uploads = [
        (
            "renamed_legacy.docx",
            b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1not-a-zip",
            "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        ),
        (
            "missing_doc_xml.docx",
            zip_missing_doc_xml,
            "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        ),
        (
            "broken_xml.docx",
            bad_xml_docx,
            "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        ),
        ("corrupt.pdf", b"not-a-valid-pdf-stream", "application/pdf"),
        ("encrypted.pdf", encrypted_pdf_bytes, "application/pdf"),
    ]

    for filename, payload, mime in invalid_uploads:
        # 1. /api/v1/sessions/upload must return HTTP 400 (never 500 or 404)
        up_resp = client.post(
            "/api/v1/sessions/upload",
            files={"file": (filename, payload, mime)},
        )
        assert up_resp.status_code == 400, f"sessions/upload {filename}: {up_resp.status_code} {up_resp.text}"
        assert up_resp.json().get("detail")

        # 2. /api/v1/corpus/ingest must also return HTTP 400 (never 500 or 404)
        ingest_resp = client.post(
            "/api/v1/corpus/ingest",
            data={"tag_id": "global"},
            files={"files": (filename, payload, mime)},
        )
        assert (
            ingest_resp.status_code == 400
        ), f"corpus/ingest {filename}: {ingest_resp.status_code} {ingest_resp.text}"
        assert ingest_resp.json().get("detail")


