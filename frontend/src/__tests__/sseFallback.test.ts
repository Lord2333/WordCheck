import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { ApiError, __resetSseFallbackForTests, apiClient } from "../api/client";
import type {
  ReviewSseCancelledEvent,
  ReviewSseChunkErrorEvent,
  ReviewSseDoneEvent,
  ReviewSseErrorEvent,
  ReviewSseIssuesEvent,
  ReviewSseProgressEvent,
  ReviewStartResponse,
  ReviewStatusResponse,
} from "../api/types";

function jsonResponse(
  body: unknown,
  init: { status?: number; headers?: Record<string, string> } = {}
): Response {
  return new Response(JSON.stringify(body), {
    status: init.status ?? 200,
    headers: {
      "Content-Type": "application/json",
      "X-WordCheck-API": "1",
      ...(init.headers ?? {}),
    },
  });
}

function makeStartResponse(overrides: Partial<ReviewStartResponse> = {}): ReviewStartResponse {
  return {
    job_id: "job_001",
    session_id: "sess_1",
    status: "reviewing",
    stage: "init",
    percent: 5,
    message: "初始化审校任务",
    next_cursor: 1,
    done: false,
    events: [
      {
        type: "progress",
        stage: "init",
        percent: 5,
        message: "初始化审校任务",
      },
    ],
    ...overrides,
  };
}

function makeStatusResponse(overrides: Partial<ReviewStatusResponse> = {}): ReviewStatusResponse {
  return {
    job_id: "job_001",
    session_id: "sess_1",
    status: "reviewing",
    stage: "lexicon",
    percent: 50,
    completed: 1,
    total: 2,
    message: "正在扫描术语",
    streamed_issue_count: 0,
    total_issues: 0,
    failed_chunks: [],
    cancelled: false,
    error_detail: null,
    done: false,
    next_cursor: 1,
    events: [],
    ...overrides,
  };
}

describe("apiClient.streamReview proxy detection & JSON polling fallback", () => {
  beforeEach(() => {
    vi.useFakeTimers();
    __resetSseFallbackForTests();
  });

  afterEach(() => {
    __resetSseFallbackForTests();
    vi.useRealTimers();
    vi.unstubAllGlobals();
    vi.restoreAllMocks();
  });

  it.each([403, 406, 502, 504])(
    "falls back to /review/start + /review/status when proxy returns %i without X-WordCheck-API and latches for subsequent calls",
    async (proxyStatus) => {
      const requestedUrls: string[] = [];
      let statusPollCount = 0;

      const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
        const url = String(input);
        requestedUrls.push(url);

        if (url.endsWith("/review/stream")) {
          return new Response("<html><body>Proxy blocked SSE</body></html>", {
            status: proxyStatus,
            headers: { "Content-Type": "text/html" },
          });
        }

        if (url.endsWith("/review/start")) {
          return jsonResponse(
            makeStartResponse({
              job_id: `job_${proxyStatus}`,
              next_cursor: 1,
              events: [
                {
                  type: "progress",
                  stage: "init",
                  percent: 10,
                  message: "启动审校",
                },
              ],
            })
          );
        }

        if (url.includes("/review/status")) {
          statusPollCount += 1;
          if (statusPollCount === 1) {
            return jsonResponse(
              makeStatusResponse({
                job_id: `job_${proxyStatus}`,
                stage: "lexicon",
                percent: 60,
                next_cursor: 3,
                events: [
                  {
                    type: "progress",
                    stage: "lexicon",
                    percent: 60,
                    message: "词库检查中",
                  },
                  {
                    type: "issues",
                    stage: "lexicon",
                    issue_count: 3,
                  },
                ],
              })
            );
          }
          return jsonResponse(
            makeStatusResponse({
              job_id: `job_${proxyStatus}`,
              status: "reviewed",
              stage: "complete",
              percent: 100,
              total_issues: 3,
              done: true,
              next_cursor: 4,
              events: [
                {
                  type: "done",
                  session_id: "sess_1",
                  status: "reviewed",
                  cancelled: false,
                  total_issues: 3,
                  failed_chunks: [],
                },
              ],
            })
          );
        }

        throw new Error(`Unexpected URL: ${url}`);
      });

      vi.stubGlobal("fetch", fetchMock);

      const eventOrder: string[] = [];
      const progressEvents: ReviewSseProgressEvent[] = [];
      const issueEvents: ReviewSseIssuesEvent[] = [];
      const doneEvents: ReviewSseDoneEvent[] = [];

      const firstPromise = apiClient.streamReview(
        "sess_1",
        { mode: "offline", profile_id: "default" },
        {
          onProgress: (ev) => {
            eventOrder.push(`progress:${ev.percent}`);
            progressEvents.push(ev);
          },
          onIssues: (ev) => {
            eventOrder.push(`issues:${ev.issue_count ?? ev.issues?.length ?? 0}`);
            issueEvents.push(ev);
          },
          onDone: (ev) => {
            eventOrder.push(`done:${ev.total_issues}`);
            doneEvents.push(ev);
          },
        },
        new AbortController().signal
      );

      await vi.runAllTimersAsync();
      await firstPromise;

      expect(requestedUrls).toEqual([
        "/api/v1/sessions/sess_1/review/stream",
        "/api/v1/sessions/sess_1/review/start",
        `/api/v1/sessions/sess_1/review/status?job_id=job_${proxyStatus}&after=1`,
        `/api/v1/sessions/sess_1/review/status?job_id=job_${proxyStatus}&after=3`,
      ]);
      expect(eventOrder).toEqual(["progress:10", "progress:60", "issues:3", "done:3"]);
      expect(progressEvents).toHaveLength(2);
      expect(issueEvents).toHaveLength(1);
      expect(issueEvents[0].issue_count).toBe(3);
      expect(issueEvents[0].issues).toBeUndefined();
      expect(doneEvents).toHaveLength(1);

      // Second call in the same browser session must skip /review/stream entirely
      requestedUrls.length = 0;
      statusPollCount = 0;

      const secondPromise = apiClient.streamReview(
        "sess_1",
        { mode: "offline", profile_id: "default" },
        {
          onDone: (ev) => doneEvents.push(ev),
        },
        new AbortController().signal
      );
      await vi.runAllTimersAsync();
      await secondPromise;

      expect(requestedUrls[0]).toBe("/api/v1/sessions/sess_1/review/start");
      expect(requestedUrls.some((u) => u.includes("/review/stream"))).toBe(false);
      expect(doneEvents).toHaveLength(2);
    }
  );

  it("falls back to polling when proxy returns HTTP 200 with Content-Type: text/html", async () => {
    const requestedUrls: string[] = [];

    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL) => {
        const url = String(input);
        requestedUrls.push(url);

        if (url.endsWith("/review/stream")) {
          return new Response("<!doctype html><html>Proxy Warning</html>", {
            status: 200,
            headers: { "Content-Type": "text/html; charset=utf-8" },
          });
        }
        if (url.endsWith("/review/start")) {
          return jsonResponse(
            makeStartResponse({
              job_id: "job_html",
              status: "reviewed",
              stage: "complete",
              percent: 100,
              done: true,
              next_cursor: 2,
              events: [
                { type: "progress", stage: "complete", percent: 100, message: "完成" },
                {
                  type: "done",
                  session_id: "sess_1",
                  status: "reviewed",
                  cancelled: false,
                  total_issues: 2,
                  failed_chunks: [],
                },
              ],
            })
          );
        }
        throw new Error(`Unexpected URL: ${url}`);
      })
    );

    const doneEvents: ReviewSseDoneEvent[] = [];
    await apiClient.streamReview(
      "sess_1",
      { mode: "offline" },
      { onDone: (ev) => doneEvents.push(ev) },
      new AbortController().signal
    );

    // startReview returned done=true -> no redundant /review/status call
    expect(requestedUrls).toEqual([
      "/api/v1/sessions/sess_1/review/stream",
      "/api/v1/sessions/sess_1/review/start",
    ]);
    expect(doneEvents).toHaveLength(1);
    expect(doneEvents[0].total_issues).toBe(2);
  });

  it("falls back to polling when SSE closes (EOF) without emitting a terminal event", async () => {
    const encoder = new TextEncoder();
    const requestedUrls: string[] = [];

    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL) => {
        const url = String(input);
        requestedUrls.push(url);

        if (url.endsWith("/review/stream")) {
          const stream = new ReadableStream<Uint8Array>({
            start(controller) {
              controller.enqueue(
                encoder.encode(
                  'event: progress\ndata: {"type":"progress","stage":"init","percent":10}\n\n'
                )
              );
              controller.close();
            },
          });
          return new Response(stream, {
            status: 200,
            headers: {
              "Content-Type": "text/event-stream",
              "X-WordCheck-API": "1",
            },
          });
        }
        if (url.endsWith("/review/start")) {
          return jsonResponse(makeStartResponse({ job_id: "job_eof", next_cursor: 1 }));
        }
        if (url.includes("/review/status")) {
          return jsonResponse(
            makeStatusResponse({
              job_id: "job_eof",
              status: "reviewed",
              done: true,
              total_issues: 1,
              next_cursor: 2,
              events: [
                {
                  type: "done",
                  session_id: "sess_1",
                  status: "reviewed",
                  cancelled: false,
                  total_issues: 1,
                  failed_chunks: [],
                },
              ],
            })
          );
        }
        throw new Error(`Unexpected URL: ${url}`);
      })
    );

    let doneTotal = -1;
    const promise = apiClient.streamReview(
      "sess_1",
      { mode: "offline" },
      {
        onDone: (ev) => {
          doneTotal = ev.total_issues;
        },
      },
      new AbortController().signal
    );

    await vi.runAllTimersAsync();
    await promise;

    expect(requestedUrls).toEqual([
      "/api/v1/sessions/sess_1/review/stream",
      "/api/v1/sessions/sess_1/review/start",
      "/api/v1/sessions/sess_1/review/status?job_id=job_eof&after=1",
    ]);
    expect(doneTotal).toBe(1);
  });

  it("falls back to polling when SSE fetch or stream read throws a non-abort network TypeError", async () => {
    // Subcase A: fetch throws TypeError
    const fetchUrls: string[] = [];
    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL) => {
        const url = String(input);
        fetchUrls.push(url);

        if (url.endsWith("/review/stream")) {
          throw new TypeError("Failed to fetch");
        }
        if (url.endsWith("/review/start")) {
          return jsonResponse(
            makeStartResponse({
              job_id: "job_net_fetch",
              status: "reviewed",
              done: true,
              next_cursor: 1,
              events: [
                {
                  type: "done",
                  session_id: "sess_1",
                  status: "reviewed",
                  cancelled: false,
                  total_issues: 0,
                  failed_chunks: [],
                },
              ],
            })
          );
        }
        throw new Error(`Unexpected URL: ${url}`);
      })
    );

    let doneCount = 0;
    await apiClient.streamReview(
      "sess_1",
      { mode: "offline" },
      {
        onDone: () => {
          doneCount += 1;
        },
      },
      new AbortController().signal
    );
    expect(fetchUrls).toEqual([
      "/api/v1/sessions/sess_1/review/stream",
      "/api/v1/sessions/sess_1/review/start",
    ]);
    expect(doneCount).toBe(1);

    // Subcase B: reader.read() throws TypeError mid-stream
    __resetSseFallbackForTests();
    const readUrls: string[] = [];
    let readCalls = 0;

    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL) => {
        const url = String(input);
        readUrls.push(url);

        if (url.endsWith("/review/stream")) {
          const stream = new ReadableStream<Uint8Array>({
            pull(controller) {
              readCalls += 1;
              if (readCalls === 1) {
                controller.enqueue(
                  new TextEncoder().encode(
                    'event: progress\ndata: {"type":"progress","stage":"lexicon","percent":20}\n\n'
                  )
                );
              } else {
                controller.error(new TypeError("network stream interrupted"));
              }
            },
          });
          return new Response(stream, {
            status: 200,
            headers: {
              "Content-Type": "text/event-stream",
              "X-WordCheck-API": "1",
            },
          });
        }
        if (url.endsWith("/review/start")) {
          return jsonResponse(
            makeStartResponse({
              job_id: "job_net_read",
              status: "reviewed",
              done: true,
              next_cursor: 1,
              events: [
                {
                  type: "done",
                  session_id: "sess_1",
                  status: "reviewed",
                  cancelled: false,
                  total_issues: 4,
                  failed_chunks: [],
                },
              ],
            })
          );
        }
        throw new Error(`Unexpected URL: ${url}`);
      })
    );

    let finalIssues = -1;
    await apiClient.streamReview(
      "sess_1",
      { mode: "offline" },
      {
        onDone: (ev) => {
          finalIssues = ev.total_issues;
        },
      },
      new AbortController().signal
    );

    expect(readUrls).toEqual([
      "/api/v1/sessions/sess_1/review/stream",
      "/api/v1/sessions/sess_1/review/start",
    ]);
    expect(finalIssues).toBe(4);
  });

  it("throws ApiError directly and NEVER falls back or latches when backend returns 403/404 with X-WordCheck-API: 1", async () => {
    const requestedUrls: string[] = [];

    const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
      const url = String(input);
      requestedUrls.push(url);
      if (requestedUrls.length === 1) {
        return jsonResponse(
          { detail: "当前处于纯离线锁定模式，禁止调用大模型" },
          { status: 403 }
        );
      }
      return jsonResponse({ detail: "会话不存在: sess_missing" }, { status: 404 });
    });
    vi.stubGlobal("fetch", fetchMock);

    await expect(
      apiClient.streamReview(
        "sess_1",
        { mode: "hybrid" },
        {},
        new AbortController().signal
      )
    ).rejects.toMatchObject({
      name: "ApiError",
      status: 403,
      detail: "当前处于纯离线锁定模式，禁止调用大模型",
    } satisfies Partial<ApiError>);

    // Must have called ONLY /review/stream, NEVER /review/start
    expect(requestedUrls).toEqual(["/api/v1/sessions/sess_1/review/stream"]);

    // Subsequent call must STILL hit /review/stream (proving fallback was NOT latched)
    await expect(
      apiClient.streamReview(
        "sess_missing",
        { mode: "offline" },
        {},
        new AbortController().signal
      )
    ).rejects.toMatchObject({
      name: "ApiError",
      status: 404,
      detail: "会话不存在: sess_missing",
    } satisfies Partial<ApiError>);

    expect(requestedUrls).toEqual([
      "/api/v1/sessions/sess_1/review/stream",
      "/api/v1/sessions/sess_missing/review/stream",
    ]);
  });

  it("uses adaptive polling backoff (300ms -> 500ms -> 800ms) and resets to 300ms after new events", async () => {
    const pollTimestamps: number[] = [];
    let statusCalls = 0;

    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL) => {
        const url = String(input);
        if (url.endsWith("/review/stream")) {
          return new Response("blocked", { status: 502 });
        }
        if (url.endsWith("/review/start")) {
          return jsonResponse(makeStartResponse({ job_id: "job_backoff", next_cursor: 1 }));
        }
        if (url.includes("/review/status")) {
          pollTimestamps.push(Date.now());
          statusCalls += 1;
          // Polls 1 & 2 & 3 return no new events -> intervals should be 300, 500, 800, 800
          if (statusCalls <= 3) {
            return jsonResponse(
              makeStatusResponse({
                job_id: "job_backoff",
                done: false,
                next_cursor: 1,
                events: [],
              })
            );
          }
          // Poll 4 returns a progress event -> resets interval back to 300ms
          if (statusCalls === 4) {
            return jsonResponse(
              makeStatusResponse({
                job_id: "job_backoff",
                done: false,
                next_cursor: 2,
                events: [{ type: "progress", stage: "llm", percent: 75 }],
              })
            );
          }
          // Poll 5 completes
          return jsonResponse(
            makeStatusResponse({
              job_id: "job_backoff",
              status: "reviewed",
              done: true,
              next_cursor: 3,
              total_issues: 1,
              events: [
                {
                  type: "done",
                  session_id: "sess_1",
                  status: "reviewed",
                  cancelled: false,
                  total_issues: 1,
                  failed_chunks: [],
                },
              ],
            })
          );
        }
        throw new Error(`Unexpected URL: ${url}`);
      })
    );

    const startTime = Date.now();
    const promise = apiClient.streamReview(
      "sess_1",
      { mode: "offline" },
      {},
      new AbortController().signal
    );

    await vi.runAllTimersAsync();
    await promise;

    const deltas = pollTimestamps.map((ts, idx) =>
      idx === 0 ? ts - startTime : ts - pollTimestamps[idx - 1]
    );
    expect(deltas).toEqual([300, 500, 800, 800, 300]);
  });

  it("aborts immediately during polling sleep and issues zero further requests", async () => {
    let statusCalls = 0;

    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL) => {
        const url = String(input);
        if (url.endsWith("/review/stream")) {
          return new Response("blocked", { status: 403 });
        }
        if (url.endsWith("/review/start")) {
          return jsonResponse(makeStartResponse({ job_id: "job_abort", next_cursor: 1 }));
        }
        if (url.includes("/review/status")) {
          statusCalls += 1;
          return jsonResponse(
            makeStatusResponse({
              job_id: "job_abort",
              done: false,
              next_cursor: 1,
              events: [],
            })
          );
        }
        throw new Error(`Unexpected URL: ${url}`);
      })
    );

    const controller = new AbortController();
    const promise = apiClient.streamReview(
      "sess_1",
      { mode: "offline" },
      {},
      controller.signal
    );
    // Attach rejection handler immediately to avoid unhandled rejection warnings
    const assertion = expect(promise).rejects.toMatchObject({ name: "AbortError" });

    // Let first status poll execute at 300ms
    await vi.advanceTimersByTimeAsync(300);
    expect(statusCalls).toBe(1);

    // Abort mid-sleep before the 500ms second poll fires
    await vi.advanceTimersByTimeAsync(150);
    controller.abort();

    await assertion;

    // Advance well past all poll intervals -> ZERO additional polls
    await vi.advanceTimersByTimeAsync(5000);
    expect(statusCalls).toBe(1);
  });

  it("aborts during SSE fetch without latching or falling back to polling", async () => {
    const requestedUrls: string[] = [];

    vi.stubGlobal(
      "fetch",
      vi.fn((input: RequestInfo | URL, init?: RequestInit) => {
        requestedUrls.push(String(input));
        return new Promise<Response>((_resolve, reject) => {
          init?.signal?.addEventListener("abort", () => {
            reject(new DOMException("Aborted", "AbortError"));
          });
        });
      })
    );

    const controller = new AbortController();
    const promise = apiClient.streamReview(
      "sess_1",
      { mode: "offline" },
      {},
      controller.signal
    );
    const assertion = expect(promise).rejects.toMatchObject({ name: "AbortError" });

    controller.abort();
    await assertion;

    expect(requestedUrls).toEqual(["/api/v1/sessions/sess_1/review/stream"]);

    // Subsequent call must still try SSE (not latched)
    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL) => {
        requestedUrls.push(String(input));
        return jsonResponse({ detail: "offline locked" }, { status: 403 });
      })
    );
    await expect(
      apiClient.streamReview("sess_1", { mode: "hybrid" }, {}, new AbortController().signal)
    ).rejects.toMatchObject({ status: 403 });
    expect(requestedUrls).toEqual([
      "/api/v1/sessions/sess_1/review/stream",
      "/api/v1/sessions/sess_1/review/stream",
    ]);
  });

  it("synthesizes terminal callbacks when /review/status returns done=true with empty events (SQLite eviction fallback)", async () => {
    // 1. Reviewed snapshot with empty events
    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL) => {
        const url = String(input);
        if (url.endsWith("/review/stream")) {
          return new Response("proxy 502", { status: 502 });
        }
        if (url.endsWith("/review/start")) {
          return jsonResponse(makeStartResponse({ job_id: "job_evict_ok", next_cursor: 1 }));
        }
        return jsonResponse(
          makeStatusResponse({
            job_id: "job_evict_ok",
            status: "partial_failed",
            stage: "complete",
            percent: 100,
            total_issues: 7,
            failed_chunks: [{ chunk_index: 1, block_ids: ["b2"], error: "timeout" }],
            cancelled: false,
            error_detail: null,
            done: true,
            next_cursor: 1,
            events: [],
          })
        );
      })
    );

    const doneEvents: ReviewSseDoneEvent[] = [];
    const chunkErrors: ReviewSseChunkErrorEvent[] = [];
    const p1 = apiClient.streamReview(
      "sess_1",
      { mode: "hybrid" },
      {
        onChunkError: (ev) => chunkErrors.push(ev),
        onDone: (ev) => doneEvents.push(ev),
      },
      new AbortController().signal
    );
    await vi.runAllTimersAsync();
    await p1;

    expect(doneEvents).toEqual([
      {
        type: "done",
        session_id: "sess_1",
        status: "partial_failed",
        cancelled: false,
        total_issues: 7,
        failed_chunks: [{ chunk_index: 1, block_ids: ["b2"], error: "timeout" }],
      },
    ]);
    expect(chunkErrors).toHaveLength(0);

    // 2. Cancelled snapshot with empty events
    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL) => {
        const url = String(input);
        if (url.endsWith("/review/start")) {
          return jsonResponse(makeStartResponse({ job_id: "job_evict_cancel", next_cursor: 1 }));
        }
        return jsonResponse(
          makeStatusResponse({
            job_id: "job_evict_cancel",
            status: "cancelled",
            stage: "cancelled",
            percent: 40,
            total_issues: 2,
            cancelled: true,
            done: true,
            next_cursor: 1,
            events: [],
          })
        );
      })
    );

    const cancelledEvents: ReviewSseCancelledEvent[] = [];
    const cancelDoneEvents: ReviewSseDoneEvent[] = [];
    const p2 = apiClient.streamReview(
      "sess_1",
      { mode: "hybrid" },
      {
        onCancelled: (ev) => cancelledEvents.push(ev),
        onDone: (ev) => cancelDoneEvents.push(ev),
      },
      new AbortController().signal
    );
    await vi.runAllTimersAsync();
    await p2;

    expect(cancelledEvents).toHaveLength(1);
    expect(cancelDoneEvents).toHaveLength(1);
    expect(cancelDoneEvents[0].cancelled).toBe(true);
    expect(cancelDoneEvents[0].status).toBe("cancelled");

    // 3. Failed snapshot with empty events (e.g. backend restarted mid-review)
    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL) => {
        const url = String(input);
        if (url.endsWith("/review/start")) {
          return jsonResponse(makeStartResponse({ job_id: "job_evict_fail", next_cursor: 1 }));
        }
        return jsonResponse(
          makeStatusResponse({
            job_id: "job_evict_fail",
            status: "failed",
            stage: "error",
            percent: 0,
            error_detail: "后台审校任务已中断（服务可能已重启），请重新发起审校。",
            message: "后台审校任务已中断（服务可能已重启），请重新发起审校。",
            done: true,
            next_cursor: 1,
            events: [],
          })
        );
      })
    );

    const errorEvents: ReviewSseErrorEvent[] = [];
    const failDoneEvents: ReviewSseDoneEvent[] = [];
    const p3 = apiClient.streamReview(
      "sess_1",
      { mode: "hybrid" },
      {
        onError: (ev) => errorEvents.push(ev),
        onDone: (ev) => failDoneEvents.push(ev),
      },
      new AbortController().signal
    );
    await vi.runAllTimersAsync();
    await p3;

    expect(errorEvents).toEqual([
      {
        type: "error",
        detail: "后台审校任务已中断（服务可能已重启），请重新发起审校。",
      },
    ]);
    expect(failDoneEvents).toHaveLength(0);
  });

  it("falls back when proxy returns HTTP 200 with Content-Type: application/json and synthesizes onDone when startReview returns done=true with empty events", async () => {
    const requestedUrls: string[] = [];

    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL) => {
        const url = String(input);
        requestedUrls.push(url);
        if (url.endsWith("/review/stream")) {
          return new Response(JSON.stringify({ error: "SSE not allowed by proxy" }), {
            status: 200,
            headers: { "Content-Type": "application/json" },
          });
        }
        if (url.endsWith("/review/start")) {
          return jsonResponse(
            makeStartResponse({
              job_id: "job_fast_empty",
              status: "reviewed",
              stage: "complete",
              percent: 100,
              done: true,
              next_cursor: 0,
              events: [],
            })
          );
        }
        throw new Error(`Unexpected URL: ${url}`);
      })
    );

    const doneEvents: ReviewSseDoneEvent[] = [];
    await apiClient.streamReview(
      "sess_1",
      { mode: "offline" },
      { onDone: (ev) => doneEvents.push(ev) },
      new AbortController().signal
    );

    expect(requestedUrls).toEqual([
      "/api/v1/sessions/sess_1/review/stream",
      "/api/v1/sessions/sess_1/review/start",
    ]);
    expect(doneEvents).toEqual([
      {
        type: "done",
        session_id: "sess_1",
        status: "reviewed",
        cancelled: false,
        total_issues: 0,
        failed_chunks: [],
      },
    ]);
  });

  it("aborts during in-flight /review/status fetch and during active SSE stream read without latching", async () => {
    // Subcase A: abort during pending SSE reader.read() -> rejects AbortError and never latches
    const sseUrls: string[] = [];
    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL) => {
        const url = String(input);
        sseUrls.push(url);
        if (url.endsWith("/review/stream")) {
          const stream = new ReadableStream<Uint8Array>({
            start(controller) {
              controller.enqueue(
                new TextEncoder().encode(
                  'event: progress\ndata: {"type":"progress","stage":"lexicon","percent":15}\n\n'
                )
              );
              // Keep stream open indefinitely until cancelled
            },
          });
          return new Response(stream, {
            status: 200,
            headers: {
              "Content-Type": "text/event-stream",
              "X-WordCheck-API": "1",
            },
          });
        }
        throw new Error(`Unexpected fallback URL: ${url}`);
      })
    );

    const sseController = new AbortController();
    const ssePromise = apiClient.streamReview(
      "sess_1",
      { mode: "offline" },
      {
        onProgress: () => {
          sseController.abort();
        },
      },
      sseController.signal
    );
    await expect(ssePromise).rejects.toMatchObject({ name: "AbortError" });
    expect(sseUrls).toEqual(["/api/v1/sessions/sess_1/review/stream"]);

    // Subcase B: abort during in-flight /review/status fetch -> zero further polls
    let statusAttempts = 0;
    vi.stubGlobal(
      "fetch",
      vi.fn((input: RequestInfo | URL, init?: RequestInit) => {
        const url = String(input);
        if (url.endsWith("/review/stream")) {
          return Promise.resolve(new Response("blocked", { status: 406 }));
        }
        if (url.endsWith("/review/start")) {
          return Promise.resolve(
            jsonResponse(makeStartResponse({ job_id: "job_inflight_abort", next_cursor: 1 }))
          );
        }
        if (url.includes("/review/status")) {
          statusAttempts += 1;
          return new Promise<Response>((_resolve, reject) => {
            init?.signal?.addEventListener("abort", () => {
              reject(new DOMException("Aborted", "AbortError"));
            });
          });
        }
        return Promise.reject(new Error(`Unexpected URL: ${url}`));
      })
    );

    const pollController = new AbortController();
    const pollPromise = apiClient.streamReview(
      "sess_1",
      { mode: "offline" },
      {},
      pollController.signal
    );
    const pollAssertion = expect(pollPromise).rejects.toMatchObject({ name: "AbortError" });

    // Trigger first status request at 300ms (stays pending)
    await vi.advanceTimersByTimeAsync(300);
    expect(statusAttempts).toBe(1);

    // Abort while status request is in flight
    pollController.abort();
    await pollAssertion;

    await vi.advanceTimersByTimeAsync(5000);
    expect(statusAttempts).toBe(1);
  });

  it("does NOT fall back or latch when SSE closes cleanly after an error or cancelled terminal event", async () => {
    const encoder = new TextEncoder();
    const urls: string[] = [];

    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL) => {
        const url = String(input);
        urls.push(url);
        const frame =
          urls.length === 1
            ? 'event: error\ndata: {"type":"error","detail":"上游模型超时"}\n\n'
            : 'event: cancelled\ndata: {"type":"cancelled","stage":"llm","percent":40}\n\n';
        const stream = new ReadableStream<Uint8Array>({
          start(controller) {
            controller.enqueue(encoder.encode(frame));
            controller.close();
          },
        });
        return new Response(stream, {
          status: 200,
          headers: {
            "Content-Type": "text/event-stream",
            "X-WordCheck-API": "1",
          },
        });
      })
    );

    const errors: string[] = [];
    const cancels: number[] = [];

    await apiClient.streamReview(
      "sess_1",
      { mode: "hybrid" },
      { onError: (ev) => errors.push(ev.detail) },
      new AbortController().signal
    );
    await apiClient.streamReview(
      "sess_1",
      { mode: "hybrid" },
      { onCancelled: (ev) => cancels.push(ev.percent) },
      new AbortController().signal
    );

    expect(urls).toEqual([
      "/api/v1/sessions/sess_1/review/stream",
      "/api/v1/sessions/sess_1/review/stream",
    ]);
    expect(errors).toEqual(["上游模型超时"]);
    expect(cancels).toEqual([40]);
  });
});
