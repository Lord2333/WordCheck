from __future__ import annotations

import asyncio
import json
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from app.config import RuntimeConfig
from app.engine.llm_reviewer import LlmReviewer
from app.main import create_app
from app.services.review_orchestrator import ReviewOrchestrator
from fastapi.testclient import TestClient


def _upload_txt(client: TestClient, text: str, filename: str = "report.txt") -> str:
    resp = client.post(
        "/api/v1/sessions/upload",
        files={"file": (filename, text.encode("utf-8"), "text/plain")},
    )
    assert resp.status_code == 200, resp.text
    return str(resp.json()["id"])


def _poll_until_done(
    client: TestClient,
    session_id: str,
    job_id: str,
    start_cursor: int = 0,
    timeout_sec: float = 5.0,
) -> tuple[dict[str, Any], list[dict[str, Any]], list[int]]:
    deadline = time.monotonic() + timeout_sec
    cursor = start_cursor
    collected_events: list[dict[str, Any]] = []
    cursors: list[int] = [cursor]
    last_payload: dict[str, Any] = {}

    while time.monotonic() < deadline:
        resp = client.get(
            f"/api/v1/sessions/{session_id}/review/status",
            params={"job_id": job_id, "after": cursor},
        )
        assert resp.status_code == 200, resp.text
        assert resp.headers.get("x-wordcheck-api") == "1"
        data = resp.json()
        last_payload = data
        next_cursor = int(data["next_cursor"])
        assert next_cursor >= cursor, f"cursor regressed: {cursor} -> {next_cursor}"
        collected_events.extend(data["events"])
        cursor = next_cursor
        cursors.append(cursor)
        if data["done"]:
            return last_payload, collected_events, cursors
        time.sleep(0.02)

    raise AssertionError(f"Polling timed out after {timeout_sec}s; last={last_payload}")


def test_api_header_present_on_success_and_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    static_dir = tmp_path / "dist"
    static_dir.mkdir(parents=True)
    (static_dir / "index.html").write_text("<html>SPA</html>", encoding="utf-8")

    app = create_app(
        RuntimeConfig(data_dir=tmp_path / "data", offline_only=True, static_dir=static_dir)
    )

    with TestClient(app) as client:
        # 1. Success response + CORS expose_headers
        health = client.get(
            "/api/v1/health",
            headers={"Origin": "http://localhost:5173"},
        )
        assert health.status_code == 200
        assert health.headers.get("x-wordcheck-api") == "1"
        expose = health.headers.get("access-control-expose-headers", "")
        assert "X-WordCheck-API" in expose
        assert "Content-Disposition" in expose

        # 2. Non-API SPA route must NOT receive the API identity header
        spa_resp = client.get("/")
        assert spa_resp.status_code == 200
        assert spa_resp.headers.get("x-wordcheck-api") is None

        # 3. Upload & SSE StreamingResponse must include X-WordCheck-API: 1
        sid = _upload_txt(client, "系统采用部暑方案，峰值 500Mpa。")
        with client.stream(
            "POST",
            f"/api/v1/sessions/{sid}/review/stream",
            json={"profile_id": "default", "mode": "offline"},
        ) as sse_resp:
            assert sse_resp.status_code == 200
            assert sse_resp.headers.get("x-wordcheck-api") == "1"
            _ = "".join(sse_resp.iter_text())

        # 4. --offline-only 403 error on both /review/start and /review/stream
        err_start = client.post(
            f"/api/v1/sessions/{sid}/review/start",
            json={"profile_id": "default", "mode": "hybrid"},
        )
        assert err_start.status_code == 403
        assert err_start.headers.get("x-wordcheck-api") == "1"

        err_stream = client.post(
            f"/api/v1/sessions/{sid}/review/stream",
            json={"profile_id": "default", "mode": "hybrid"},
        )
        assert err_stream.status_code == 403
        assert err_stream.headers.get("x-wordcheck-api") == "1"

        # 5. 404 unknown route, 400 invalid argument, 422 validation error
        not_found = client.get("/api/v1/nonexistent-route")
        assert not_found.status_code == 404
        assert not_found.headers.get("x-wordcheck-api") == "1"

        bad_arg = client.post(
            f"/api/v1/sessions/{sid}/review/start",
            json={"mode": "offline", "retry_chunk_indices": [0]},
        )
        assert bad_arg.status_code == 400
        assert bad_arg.headers.get("x-wordcheck-api") == "1"

        val_err = client.post(
            f"/api/v1/sessions/{sid}/review/start",
            json={"retry_chunk_indices": "not-a-list"},
        )
        assert val_err.status_code == 422
        assert val_err.headers.get("x-wordcheck-api") == "1"

    # 6. Unhandled 500 error on /api/* also includes X-WordCheck-API: 1
    def _boom_list() -> list[dict[str, Any]]:
        raise RuntimeError("simulated unexpected crash")

    monkeypatch.setattr(app.state.session_service, "list_sessions", _boom_list)
    with TestClient(app, raise_server_exceptions=False) as err_client:
        err_500 = err_client.get("/api/v1/sessions")
        assert err_500.status_code == 500
        assert err_500.headers.get("x-wordcheck-api") == "1"


def test_start_and_poll_offline_review_to_completion(tmp_path: Path) -> None:
    app = create_app(RuntimeConfig(data_dir=tmp_path))
    with TestClient(app) as client:
        sid = _upload_txt(client, "系统采用部暑方案，核心组健峰值 500Mpa。")

        start_resp = client.post(
            f"/api/v1/sessions/{sid}/review/start",
            json={"profile_id": "default", "mode": "offline"},
        )
        assert start_resp.status_code == 200, start_resp.text
        assert start_resp.headers.get("x-wordcheck-api") == "1"
        start_data = start_resp.json()

        expected_start_keys = {
            "job_id",
            "session_id",
            "status",
            "stage",
            "percent",
            "message",
            "next_cursor",
            "done",
            "events",
        }
        assert expected_start_keys.issubset(start_data.keys())
        assert start_data["session_id"] == sid
        assert start_data["job_id"]
        assert start_data["next_cursor"] == len(start_data["events"])

        all_events = list(start_data["events"])
        if start_data["done"]:
            final_status = client.get(
                f"/api/v1/sessions/{sid}/review/status",
                params={"job_id": start_data["job_id"], "after": start_data["next_cursor"]},
            ).json()
            cursors = [start_data["next_cursor"], final_status["next_cursor"]]
        else:
            final_status, polled_events, cursors = _poll_until_done(
                client,
                sid,
                start_data["job_id"],
                start_cursor=int(start_data["next_cursor"]),
            )
            all_events.extend(polled_events)

        expected_status_keys = {
            "job_id",
            "session_id",
            "status",
            "stage",
            "percent",
            "completed",
            "total",
            "message",
            "streamed_issue_count",
            "total_issues",
            "failed_chunks",
            "cancelled",
            "error_detail",
            "done",
            "next_cursor",
            "events",
        }
        assert expected_status_keys.issubset(final_status.keys())

        # Cursors must be monotonic and advance across events
        assert cursors == sorted(cursors)
        assert cursors[-1] == len(all_events)
        assert final_status["done"] is True
        assert final_status["status"] == "reviewed"
        assert final_status["cancelled"] is False
        assert final_status["error_detail"] is None
        assert final_status["percent"] == 100
        assert final_status["failed_chunks"] == []

        # Terminal done event must not be dropped
        assert any(ev.get("type") == "done" for ev in all_events)
        assert all_events[-1]["type"] == "done"

        # Buffered issues events must be lightweight (issue_count only, no raw issues array)
        issue_events = [ev for ev in all_events if ev.get("type") == "issues"]
        assert len(issue_events) >= 1
        for ev in issue_events:
            assert "issues" not in ev
            assert isinstance(ev.get("issue_count"), int)
            assert ev["issue_count"] > 0
        assert final_status["streamed_issue_count"] == sum(ev["issue_count"] for ev in issue_events)

        # Verify consistency with SQLite persisted review_issues
        detail = client.get(f"/api/v1/sessions/{sid}").json()
        assert detail["status"] == "reviewed"
        assert len(detail["issues"]) == final_status["total_issues"]
        assert final_status["total_issues"] >= 2

        # Negative after clamps cleanly to 0 and replays all buffered events
        replay = client.get(
            f"/api/v1/sessions/{sid}/review/status",
            params={"job_id": start_data["job_id"], "after": -10},
        )
        assert replay.status_code == 200
        replay_data = replay.json()
        assert len(replay_data["events"]) == len(all_events)
        assert replay_data["next_cursor"] == len(all_events)


def test_start_review_preflight_errors_return_sync_http_status(tmp_path: Path) -> None:
    # 1. --offline-only forbids hybrid synchronously with 403
    app_offline = create_app(RuntimeConfig(data_dir=tmp_path / "offline", offline_only=True))
    with TestClient(app_offline) as client:
        sid = _upload_txt(client, "系统采用部暑方案。")

        resp_403 = client.post(
            f"/api/v1/sessions/{sid}/review/start",
            json={"profile_id": "default", "mode": "hybrid"},
        )
        assert resp_403.status_code == 403
        assert resp_403.headers.get("x-wordcheck-api") == "1"

        # 2. Missing session -> 404
        resp_404_sess = client.post(
            "/api/v1/sessions/sess_does_not_exist/review/start",
            json={"mode": "offline"},
        )
        assert resp_404_sess.status_code == 404
        assert resp_404_sess.headers.get("x-wordcheck-api") == "1"

        # 3. Missing profile -> 404
        resp_404_prof = client.post(
            f"/api/v1/sessions/{sid}/review/start",
            json={"profile_id": "missing_profile", "mode": "offline"},
        )
        assert resp_404_prof.status_code == 404

        # 4. Offline mode with retry_chunk_indices -> 400
        resp_400_retry = client.post(
            f"/api/v1/sessions/{sid}/review/start",
            json={"mode": "offline", "retry_chunk_indices": [0]},
        )
        assert resp_400_retry.status_code == 400
        assert resp_400_retry.headers.get("x-wordcheck-api") == "1"

        # 5. Empty retry_chunk_indices -> 200 immediate done no-op
        resp_noop = client.post(
            f"/api/v1/sessions/{sid}/review/start",
            json={"mode": "offline", "retry_chunk_indices": []},
        )
        assert resp_noop.status_code == 200
        noop_data = resp_noop.json()
        assert noop_data["done"] is True
        assert noop_data["next_cursor"] == 1
        assert noop_data["events"][0]["type"] == "done"

        # 6. Empty POST body defaults cleanly to offline default profile
        resp_empty = client.post(
            f"/api/v1/sessions/{sid}/review/start",
            headers={"Content-Type": "application/json"},
        )
        assert resp_empty.status_code == 200
        _poll_until_done(client, sid, resp_empty.json()["job_id"], int(resp_empty.json()["next_cursor"]))

    # 7. --lan-llm-only forbids public endpoint synchronously with 403, missing endpoint returns 404
    app_lan = create_app(RuntimeConfig(data_dir=tmp_path / "lan", lan_llm_only=True))
    with TestClient(app_lan) as client:
        sid = _upload_txt(client, "系统测试。")

        # No endpoints configured -> 404
        resp_404_ep = client.post(
            f"/api/v1/sessions/{sid}/review/start",
            json={"mode": "hybrid"},
        )
        assert resp_404_ep.status_code == 404

        pub_ep = client.post(
            "/api/v1/settings/endpoints",
            json={
                "name": "public",
                "base_url": "http://8.8.8.8:8000/v1",
                "api_key": "",
                "model": "mock",
            },
        ).json()
        resp_403_lan = client.post(
            f"/api/v1/sessions/{sid}/review/start",
            json={"mode": "hybrid", "endpoint_id": pub_ep["id"]},
        )
        assert resp_403_lan.status_code == 403
        assert resp_403_lan.headers.get("x-wordcheck-api") == "1"


def test_cancel_running_polling_job(tmp_path: Path) -> None:
    config = RuntimeConfig(data_dir=tmp_path)
    app = create_app(config)

    worker_started = asyncio.Event()
    worker_cancelled = asyncio.Event()

    class _SlowCompletions:
        def __init__(self) -> None:
            self.calls = 0

        async def create(self, **kwargs: Any) -> Any:
            idx = self.calls
            self.calls += 1
            if idx == 0:
                return SimpleNamespace(
                    choices=[SimpleNamespace(message=SimpleNamespace(content="[]"))]
                )
            worker_started.set()
            try:
                await asyncio.sleep(30)
                return SimpleNamespace(
                    choices=[SimpleNamespace(message=SimpleNamespace(content="[]"))]
                )
            except asyncio.CancelledError:
                worker_cancelled.set()
                raise

    slow_client = SimpleNamespace(chat=SimpleNamespace(completions=_SlowCompletions()))
    app.state.review_orchestrator = ReviewOrchestrator(
        app.state.db,
        config,
        llm_reviewer_factory=lambda cfg: LlmReviewer(
            cfg, client_factory=lambda _ep: slow_client, max_retries=0
        ),
    )

    with TestClient(app) as client:
        ep = client.post(
            "/api/v1/settings/endpoints",
            json={
                "name": "slow-local",
                "base_url": "http://127.0.0.1:11434/v1",
                "api_key": "",
                "model": "mock-slow",
                "max_chunk_chars": 20,
                "concurrency": 2,
                "timeout_sec": 30,
            },
        ).json()

        sid = _upload_txt(
            client,
            "第一段用于快速返回的分块内容。\n\n第二段用于长时间阻塞以便验证取消接口生效。",
            filename="slow.txt",
        )

        start_resp = client.post(
            f"/api/v1/sessions/{sid}/review/start",
            json={"mode": "hybrid", "endpoint_id": ep["id"]},
        )
        assert start_resp.status_code == 200, start_resp.text
        start_data = start_resp.json()
        job_id = start_data["job_id"]

        # Wait until the slow second LLM worker is actually in flight
        deadline = time.monotonic() + 3.0
        while not worker_started.is_set() and time.monotonic() < deadline:
            time.sleep(0.02)
        assert worker_started.is_set(), "Slow LLM worker did not start in time"

        cancel_resp = client.post(f"/api/v1/sessions/{sid}/review/cancel")
        assert cancel_resp.status_code == 200
        assert cancel_resp.json()["cancelled"] is True

        final_status, events, _ = _poll_until_done(
            client,
            sid,
            job_id,
            start_cursor=int(start_data["next_cursor"]),
        )
        assert final_status["done"] is True
        assert final_status["cancelled"] is True
        assert final_status["status"] == "cancelled"
        assert final_status["message"] == "审校已取消"
        assert any(ev.get("type") == "done" and ev.get("cancelled") is True for ev in events)
        assert worker_cancelled.is_set()

        detail = client.get(f"/api/v1/sessions/{sid}").json()
        assert detail["status"] == "cancelled"


def test_status_fallback_after_job_eviction(tmp_path: Path) -> None:
    app = create_app(RuntimeConfig(data_dir=tmp_path))
    with TestClient(app) as client:
        sid = _upload_txt(client, "系统采用部暑方案，峰值 500Mpa。")

        start_resp = client.post(
            f"/api/v1/sessions/{sid}/review/start",
            json={"mode": "offline"},
        )
        assert start_resp.status_code == 200
        start_data = start_resp.json()
        job_id = start_data["job_id"]

        if not start_data["done"]:
            final_live, _, _ = _poll_until_done(
                client, sid, job_id, int(start_data["next_cursor"])
            )
            expected_total = final_live["total_issues"]
        else:
            expected_total = len(client.get(f"/api/v1/sessions/{sid}").json()["issues"])

        assert expected_total >= 2

        # Clear in-memory _jobs to simulate TTL eviction or process restart
        app.state.review_orchestrator._jobs.clear()

        # Query WITH evicted job_id
        fallback_with_id = client.get(
            f"/api/v1/sessions/{sid}/review/status",
            params={"job_id": job_id, "after": 3},
        )
        assert fallback_with_id.status_code == 200
        assert fallback_with_id.headers.get("x-wordcheck-api") == "1"
        fb_data = fallback_with_id.json()
        assert fb_data["session_id"] == sid
        assert fb_data["done"] is True
        assert fb_data["status"] == "reviewed"
        assert fb_data["total_issues"] == expected_total
        assert fb_data["cancelled"] is False
        assert fb_data["next_cursor"] >= 3

        # Query WITHOUT job_id also returns SQLite terminal snapshot
        fallback_no_id = client.get(f"/api/v1/sessions/{sid}/review/status")
        assert fallback_no_id.status_code == 200
        fb_no_id = fallback_no_id.json()
        assert fb_no_id["done"] is True
        assert fb_no_id["status"] == "reviewed"
        assert fb_no_id["total_issues"] == expected_total

        # Missing session still returns 404
        missing_status = client.get("/api/v1/sessions/sess_missing/review/status")
        assert missing_status.status_code == 404
        assert missing_status.headers.get("x-wordcheck-api") == "1"

        # Eviction policy: stale (>30min) and overflow (>200) finished jobs are evicted,
        # while active (done=False) jobs are preserved
        orch = app.state.review_orchestrator
        from app.services.review_orchestrator import ReviewJobState

        now = time.monotonic()
        active_job = ReviewJobState(job_id="job_active", session_id=sid, done=False)
        orch._jobs[active_job.job_id] = active_job
        expired_job = ReviewJobState(
            job_id="job_expired",
            session_id=sid,
            done=True,
            finished_at=now - 31 * 60,
        )
        orch._jobs[expired_job.job_id] = expired_job
        for idx in range(210):
            jid = f"job_fin_{idx:03d}"
            orch._jobs[jid] = ReviewJobState(
                job_id=jid,
                session_id=sid,
                done=True,
                created_at=now - 500 + idx,
                finished_at=now - 500 + idx,
            )

        orch._evict_finished_jobs(now=now)
        assert "job_active" in orch._jobs
        assert "job_expired" not in orch._jobs
        finished_remaining = [j for j in orch._jobs.values() if j.done]
        assert len(finished_remaining) == 200
        # Oldest 10 finished jobs evicted, newest 200 retained
        assert "job_fin_000" not in orch._jobs
        assert "job_fin_009" not in orch._jobs
        assert "job_fin_010" in orch._jobs
        assert "job_fin_209" in orch._jobs


@pytest.mark.anyio
async def test_superseded_sse_stream_disconnect_does_not_cancel_new_review(
    tmp_path: Path,
) -> None:
    """Disconnecting an older superseded SSE stream must NOT cancel a newer active review."""
    config = RuntimeConfig(data_dir=tmp_path)
    app = create_app(config)
    svc = app.state.session_service
    sess = svc.create_session_from_upload(
        "第一段文本。\n\n第二段文本用于测试并发覆盖不误杀新任务。".encode(),
        "race_sse.txt",
    )
    ep_row_id = "ep_race"
    with app.state.db.connect() as conn:
        conn.execute(
            """
            INSERT INTO llm_endpoints (
                id, name, base_url, api_key_encrypted, model,
                temperature, max_chunk_chars, concurrency, timeout_sec, is_default
            )
            VALUES (?, ?, ?, '', ?, 0.1, 20, 2, 30, 1)
            """,
            (ep_row_id, "race-local", "http://127.0.0.1:11434/v1", "mock"),
        )

    stream_a_started = asyncio.Event()
    stream_a_cancelled_frame = asyncio.Event()
    stream_a_allow_disconnect = asyncio.Event()
    stream_b_release = asyncio.Event()
    call_counter = {"n": 0}

    class _RaceCompletions:
        async def create(self, **kwargs: Any) -> Any:
            call_num = call_counter["n"]
            call_counter["n"] += 1
            if call_num == 0:
                return SimpleNamespace(
                    choices=[SimpleNamespace(message=SimpleNamespace(content="[]"))]
                )
            if call_num == 1:
                stream_a_started.set()
                await asyncio.sleep(30)
                return SimpleNamespace(
                    choices=[SimpleNamespace(message=SimpleNamespace(content="[]"))]
                )
            # Subsequent calls belong to Job B
            await asyncio.wait_for(stream_b_release.wait(), timeout=5.0)
            return SimpleNamespace(
                choices=[SimpleNamespace(message=SimpleNamespace(content="[]"))]
            )

    race_client = SimpleNamespace(chat=SimpleNamespace(completions=_RaceCompletions()))
    orchestrator = ReviewOrchestrator(
        app.state.db,
        config,
        llm_reviewer_factory=lambda cfg: LlmReviewer(
            cfg, client_factory=lambda _ep: race_client, max_retries=0
        ),
    )
    cancel_calls: list[str] = []
    orig_cancel = orchestrator.cancel_review

    def _tracked_cancel(sid: str) -> bool:
        cancel_calls.append(sid)
        return orig_cancel(sid)

    orchestrator.cancel_review = _tracked_cancel  # type: ignore[method-assign]
    app.state.review_orchestrator = orchestrator

    req_body = json.dumps({"mode": "hybrid", "endpoint_id": ep_row_id}).encode("utf-8")
    request_sent = False

    async def _receive() -> dict[str, Any]:
        nonlocal request_sent
        if not request_sent:
            request_sent = True
            return {"type": "http.request", "body": req_body, "more_body": False}
        await asyncio.wait_for(stream_a_allow_disconnect.wait(), timeout=5.0)
        return {"type": "http.disconnect"}

    async def _send(message: dict[str, Any]) -> None:
        if message.get("type") == "http.response.body":
            chunk = message.get("body", b"").decode("utf-8", errors="ignore")
            if '"type": "cancelled"' in chunk:
                stream_a_cancelled_frame.set()
                # Hold _send before "done" frame is ever consumed so completed stays False
                # when ASGI http.disconnect cancels Stream A.
                await asyncio.sleep(30)

    scope = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": "POST",
        "scheme": "http",
        "path": f"/api/v1/sessions/{sess['id']}/review/stream",
        "raw_path": f"/api/v1/sessions/{sess['id']}/review/stream".encode("ascii"),
        "query_string": b"",
        "headers": [
            (b"content-type", b"application/json"),
            (b"content-length", str(len(req_body)).encode("ascii")),
        ],
        "client": ("127.0.0.1", 54322),
        "server": ("testserver", 80),
    }

    sse_task = asyncio.create_task(app(scope, _receive, _send))
    try:
        await asyncio.wait_for(stream_a_started.wait(), timeout=3.0)

        # Start Job B on the same session, superseding SSE Stream A
        job_b = await orchestrator.start_review_job(
            session_id=sess["id"],
            profile_id="default",
            mode="hybrid",
            endpoint_id=ep_row_id,
        )

        # Wait until Stream A is stalled before "done", then disconnect Stream A
        await asyncio.wait_for(stream_a_cancelled_frame.wait(), timeout=3.0)
        stream_a_allow_disconnect.set()
        await asyncio.wait_for(sse_task, timeout=3.0)

        # Superseded Stream A must NOT call unscoped cancel_review or trip Job B!
        assert cancel_calls == []
        job_b_state = orchestrator._jobs[job_b.job_id]
        assert job_b_state.cancel_event is not None
        assert not job_b_state.cancel_event.is_set()

        # Let Job B complete cleanly
        stream_b_release.set()
        assert job_b_state.task is not None
        await asyncio.wait_for(job_b_state.task, timeout=3.0)

        final_b = orchestrator.get_review_job_status(sess["id"], job_id=job_b.job_id)
        assert final_b.done is True
        assert final_b.cancelled is False
        assert final_b.status == "reviewed"
    finally:
        stream_a_allow_disconnect.set()
        stream_b_release.set()
        await orchestrator.shutdown()
        if not sse_task.done():
            sse_task.cancel()
            await asyncio.gather(sse_task, return_exceptions=True)


def test_lifespan_shutdown_and_background_runtime_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # 1. FastAPI lifespan cleanly shuts down an in-flight slow polling job on app exit
    config1 = RuntimeConfig(data_dir=tmp_path / "shutdown")
    app1 = create_app(config1)

    worker_started = asyncio.Event()
    worker_cancelled = asyncio.Event()

    class _BlockingCompletions:
        async def create(self, **kwargs: Any) -> Any:
            worker_started.set()
            try:
                await asyncio.sleep(30)
                return SimpleNamespace(
                    choices=[SimpleNamespace(message=SimpleNamespace(content="[]"))]
                )
            except asyncio.CancelledError:
                worker_cancelled.set()
                raise

    blocking_client = SimpleNamespace(chat=SimpleNamespace(completions=_BlockingCompletions()))
    app1.state.review_orchestrator = ReviewOrchestrator(
        app1.state.db,
        config1,
        llm_reviewer_factory=lambda cfg: LlmReviewer(
            cfg, client_factory=lambda _ep: blocking_client, max_retries=0
        ),
    )

    with TestClient(app1) as client1:
        ep = client1.post(
            "/api/v1/settings/endpoints",
            json={
                "name": "shutdown-local",
                "base_url": "http://127.0.0.1:11434/v1",
                "api_key": "",
                "model": "mock-slow",
            },
        ).json()
        sid1 = _upload_txt(client1, "测试应用关闭时优雅清理后台审校任务。", filename="shutdown.txt")
        start1 = client1.post(
            f"/api/v1/sessions/{sid1}/review/start",
            json={"mode": "hybrid", "endpoint_id": ep["id"]},
        )
        assert start1.status_code == 200
        deadline = time.monotonic() + 3.0
        while not worker_started.is_set() and time.monotonic() < deadline:
            time.sleep(0.02)
        assert worker_started.is_set()

    # Exiting `with TestClient(app1)` triggers FastAPI lifespan shutdown -> orchestrator.shutdown()
    assert worker_cancelled.is_set()
    assert all(
        job.task is None or job.task.done()
        for job in app1.state.review_orchestrator._jobs.values()
    )
    assert all(
        job.message == "审校已取消"
        for job in app1.state.review_orchestrator._jobs.values()
    )
    assert app1.state.session_service.get_session_detail(sid1)["status"] == "cancelled"

    # 2. Background exception after priming surfaces cleanly as failed status + error event
    config2 = RuntimeConfig(data_dir=tmp_path / "bg_error")
    app2 = create_app(config2)

    from app.engine.lexicon_checker import LexiconChecker

    def _boom_check(self: Any, blocks: Any, profile_id: Any) -> Any:
        raise RuntimeError("simulated background lexicon failure")

    monkeypatch.setattr(LexiconChecker, "check", _boom_check)
    with TestClient(app2) as client2:
        sid2 = _upload_txt(client2, "系统采用部暑方案。", filename="bg_err.txt")
        start2 = client2.post(f"/api/v1/sessions/{sid2}/review/start", json={"mode": "offline"})
        assert start2.status_code == 200
        start2_data = start2.json()
        final2, events2, _ = _poll_until_done(
            client2, sid2, start2_data["job_id"], int(start2_data["next_cursor"])
        )
        assert final2["done"] is True
        assert final2["status"] == "failed"
        assert "simulated background lexicon failure" in (final2["error_detail"] or "")
        assert any(ev.get("type") == "error" for ev in events2)

        # 3. Orphaned SQLite 'reviewing' status with no live job returns terminal fallback (no infinite poll)
        app2.state.review_orchestrator._jobs.clear()
        with app2.state.db.connect() as conn:
            conn.execute("UPDATE review_sessions SET status = 'reviewing' WHERE id = ?", (sid2,))
        orphan_resp = client2.get(f"/api/v1/sessions/{sid2}/review/status")
        assert orphan_resp.status_code == 200
        orphan_data = orphan_resp.json()
        assert orphan_data["done"] is True
        assert orphan_data["status"] == "failed"
        assert orphan_data["error_detail"]


def test_retry_polling_job_updates_completion_message(tmp_path: Path) -> None:
    """Retried polling jobs (Path A) must replace stale '开始重试 ...' message on completion."""
    config = RuntimeConfig(data_dir=tmp_path)
    app = create_app(config)

    call_count = {"n": 0}

    class _FlakyRetryCompletions:
        async def create(self, **kwargs: Any) -> Any:
            call_count["n"] += 1
            # Call 1 (initial run) and Call 2 (first retry) fail; Call 3 (second retry) succeeds
            if call_count["n"] <= 2:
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

    flaky_client = SimpleNamespace(chat=SimpleNamespace(completions=_FlakyRetryCompletions()))
    app.state.review_orchestrator = ReviewOrchestrator(
        app.state.db,
        config,
        llm_reviewer_factory=lambda cfg: LlmReviewer(
            cfg, client_factory=lambda _ep: flaky_client, max_retries=0
        ),
    )

    with TestClient(app) as client:
        ep = client.post(
            "/api/v1/settings/endpoints",
            json={
                "name": "retry-local",
                "base_url": "http://127.0.0.1:11434/v1",
                "api_key": "",
                "model": "mock-retry",
            },
        ).json()
        sid = _upload_txt(client, "系统吞吐量达到 1000 QPS。", filename="retry_msg.txt")

        # Initial hybrid run fails chunk 0 -> partial_failed
        init_start = client.post(
            f"/api/v1/sessions/{sid}/review/start",
            json={"mode": "hybrid", "endpoint_id": ep["id"]},
        ).json()
        init_final, _, _ = _poll_until_done(
            client, sid, init_start["job_id"], int(init_start["next_cursor"])
        )
        assert init_final["status"] == "partial_failed"
        assert len(init_final["failed_chunks"]) == 1

        # First retry still fails -> message must update to partial-failed summary, not stale "开始重试..."
        retry1_start = client.post(
            f"/api/v1/sessions/{sid}/review/start",
            json={"mode": "hybrid", "endpoint_id": ep["id"], "retry_chunk_indices": [0]},
        ).json()
        assert retry1_start["message"].startswith("开始重试")
        retry1_final, _, _ = _poll_until_done(
            client, sid, retry1_start["job_id"], int(retry1_start["next_cursor"])
        )
        assert retry1_final["done"] is True
        assert retry1_final["status"] == "partial_failed"
        assert retry1_final["stage"] == "complete"
        assert retry1_final["percent"] == 100
        assert not retry1_final["message"].startswith("开始重试")
        assert retry1_final["message"] == (
            f"审校完成（1 个分块失败），共 {retry1_final['total_issues']} 条问题"
        )

        # Second retry succeeds -> message must update to full completion summary
        retry2_start = client.post(
            f"/api/v1/sessions/{sid}/review/start",
            json={"mode": "hybrid", "endpoint_id": ep["id"], "retry_chunk_indices": [0]},
        ).json()
        assert retry2_start["message"].startswith("开始重试")
        retry2_final, _, _ = _poll_until_done(
            client, sid, retry2_start["job_id"], int(retry2_start["next_cursor"])
        )
        assert retry2_final["done"] is True
        assert retry2_final["status"] == "reviewed"
        assert retry2_final["stage"] == "complete"
        assert retry2_final["percent"] == 100
        assert retry2_final["failed_chunks"] == []
        assert retry2_final["total_issues"] >= 1
        assert retry2_final["message"] == f"审校完成，共 {retry2_final['total_issues']} 条问题"


