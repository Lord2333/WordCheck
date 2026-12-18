import type {
  AcceptIssueRequest,
  AcceptIssueResponse,
  BatchAcceptRequest,
  BatchAcceptResponse,
  CancelReviewResponse,
  ConfusionRule,
  CorpusDataFormat,
  CorpusDocument,
  CorpusImportRequest,
  CorpusImportResponse,
  CorpusIngestResponse,
  CorpusKind,
  CreateDesensitizeRuleRequest,
  CreateEndpointRequest,
  CreateProfileRequest,
  CreateTagRequest,
  DesensitizePreviewResponse,
  DesensitizeRule,
  EditBlockResponse,
  EndpointTestResponse,
  ExportMode,
  IgnoreIssueResponse,
  LexiconTag,
  LexiconTerm,
  LlmEndpoint,
  RecheckBlockResponse,
  ReviewProfile,
  ReviewSseEvent,
  ReviewStartResponse,
  ReviewStatusResponse,
  ReviewStreamHandlers,
  ReviewStreamRequest,
  RuntimeStatus,
  SessionDetail,
  SessionStatus,
  SessionSummary,
  SessionUploadResponse,
  TermCollocation,
  TestDesensitizeRequest,
  TestDesensitizeResponse,
  UndoRedoResponse,
  UpdateDesensitizeRuleRequest,
  UpdateEndpointRequest,
  UpdateProfileRequest,
  UpsertConfusionRequest,
  UpsertTermRequest,
  WhitelistIssueRequest,
  WhitelistIssueResponse,
} from "./types";

const API_BASE = "/api/v1";

export class ApiError extends Error {
  readonly status: number;
  readonly detail: string;

  constructor(status: number, detail: string) {
    super(detail || `HTTP ${status}`);
    this.name = "ApiError";
    this.status = status;
    this.detail = detail || `HTTP ${status}`;
  }
}

async function parseErrorDetail(response: Response): Promise<string> {
  const contentType = response.headers.get("content-type") ?? "";
  try {
    if (contentType.includes("application/json")) {
      const data = (await response.json()) as { detail?: unknown; message?: unknown };
      if (typeof data.detail === "string" && data.detail.trim()) {
        return data.detail;
      }
      if (Array.isArray(data.detail)) {
        return data.detail
          .map((item) =>
            typeof item === "object" && item !== null && "msg" in item
              ? String((item as { msg: unknown }).msg)
              : String(item)
          )
          .join("; ");
      }
      if (typeof data.message === "string" && data.message.trim()) {
        return data.message;
      }
    }
    const text = (await response.text()).trim();
    if (text) {
      return text;
    }
  } catch {
    // Fall back to HTTP status text below.
  }
  return response.statusText || `请求失败 (${response.status})`;
}

async function requestJson<T>(path: string, init: RequestInit = {}): Promise<T> {
  const headers = new Headers(init.headers);
  if (init.body !== undefined && !(init.body instanceof FormData) && !headers.has("Content-Type")) {
    headers.set("Content-Type", "application/json");
  }

  const response = await fetch(`${API_BASE}${path}`, {
    ...init,
    headers,
  });

  if (!response.ok) {
    throw new ApiError(response.status, await parseErrorDetail(response));
  }

  return (await response.json()) as T;
}

function buildQuery(params: Record<string, string | number | boolean | null | undefined>): string {
  const sp = new URLSearchParams();
  for (const [key, value] of Object.entries(params)) {
    if (value !== undefined && value !== null && value !== "") {
      sp.set(key, String(value));
    }
  }
  const qs = sp.toString();
  return qs ? `?${qs}` : "";
}

function parseFilenameFromDisposition(disposition: string | null, fallback: string): string {
  if (!disposition) {
    return fallback;
  }
  const starMatch = disposition.match(/filename\*\s*=\s*UTF-8''([^;\n]+)/i);
  if (starMatch?.[1]) {
    try {
      return decodeURIComponent(starMatch[1].trim().replace(/^"|"$/g, ""));
    } catch {
      // Fall through to plain filename match.
    }
  }
  const plainMatch = disposition.match(/filename\s*=\s*"?([^";\n]+)"?/i);
  if (plainMatch?.[1]) {
    return plainMatch[1].trim();
  }
  return fallback;
}

const API_IDENTITY_HEADER = "X-WordCheck-API";
const POLL_INTERVALS_MS = [300, 500, 800] as const;

let sseFallbackLatched = false;

export function __resetSseFallbackForTests(): void {
  sseFallbackLatched = false;
}

function isWordCheckApiResponse(response: Response): boolean {
  return response.headers.get(API_IDENTITY_HEADER)?.trim() === "1";
}

function isEventStreamResponse(response: Response): boolean {
  const contentType = (response.headers.get("content-type") ?? "").toLowerCase();
  return contentType.includes("text/event-stream");
}

function createAbortError(): Error {
  if (typeof DOMException !== "undefined") {
    return new DOMException("Aborted", "AbortError");
  }
  const err = new Error("Aborted");
  err.name = "AbortError";
  return err;
}

function isAbortError(err: unknown, signal?: AbortSignal): boolean {
  if (signal?.aborted) {
    return true;
  }
  if (typeof err === "object" && err !== null && "name" in err) {
    return (err as { name?: unknown }).name === "AbortError";
  }
  return false;
}

function toAbortError(err: unknown): unknown {
  if (
    typeof err === "object" &&
    err !== null &&
    "name" in err &&
    (err as { name?: unknown }).name === "AbortError"
  ) {
    return err;
  }
  return createAbortError();
}

function sleepWithSignal(ms: number, signal?: AbortSignal): Promise<void> {
  if (signal?.aborted) {
    return Promise.reject(createAbortError());
  }
  return new Promise<void>((resolve, reject) => {
    const onAbort = () => {
      clearTimeout(timer);
      reject(createAbortError());
    };
    const timer = setTimeout(() => {
      signal?.removeEventListener("abort", onAbort);
      resolve();
    }, ms);
    signal?.addEventListener("abort", onAbort, { once: true });
  });
}

function dispatchReviewEvent(
  parsed: ReviewSseEvent,
  handlers: ReviewStreamHandlers,
  eventName = ""
): string {
  const effectiveType = parsed.type || eventName;
  switch (effectiveType) {
    case "progress":
      handlers.onProgress?.(parsed as Extract<ReviewSseEvent, { type: "progress" }>);
      break;
    case "issues":
      handlers.onIssues?.(parsed as Extract<ReviewSseEvent, { type: "issues" }>);
      break;
    case "chunk_error":
      handlers.onChunkError?.(parsed as Extract<ReviewSseEvent, { type: "chunk_error" }>);
      break;
    case "cancelled":
      handlers.onCancelled?.(parsed as Extract<ReviewSseEvent, { type: "cancelled" }>);
      break;
    case "done":
      handlers.onDone?.(parsed as Extract<ReviewSseEvent, { type: "done" }>);
      break;
    case "error":
      handlers.onError?.(parsed as Extract<ReviewSseEvent, { type: "error" }>);
      break;
    default:
      break;
  }
  return effectiveType;
}

function dispatchSseFrame(rawFrame: string, handlers: ReviewStreamHandlers): string {
  const normalized = rawFrame.replace(/\r\n/g, "\n");
  let eventName = "";
  const dataLines: string[] = [];

  for (const line of normalized.split("\n")) {
    if (!line || line.startsWith(":")) {
      continue;
    }
    if (line.startsWith("event:")) {
      eventName = line.slice(6).trim();
    } else if (line.startsWith("data:")) {
      dataLines.push(line.slice(5).trimStart());
    }
  }

  if (dataLines.length === 0) {
    return "";
  }

  const rawData = dataLines.join("\n");
  let parsed: ReviewSseEvent;
  try {
    parsed = JSON.parse(rawData) as ReviewSseEvent;
  } catch {
    return "";
  }

  return dispatchReviewEvent(parsed, handlers, eventName);
}

async function pollReview(
  sessionId: string,
  payload: ReviewStreamRequest,
  handlers: ReviewStreamHandlers,
  signal?: AbortSignal
): Promise<void> {
  if (signal?.aborted) {
    throw createAbortError();
  }

  let started: ReviewStartResponse;
  try {
    started = await apiClient.startReview(sessionId, payload, signal);
  } catch (err) {
    if (isAbortError(err, signal)) {
      throw toAbortError(err);
    }
    throw err;
  }

  if (signal?.aborted) {
    throw createAbortError();
  }

  let sawDone = false;
  let sawCancelled = false;
  let sawError = false;

  const dispatchBatch = (events: ReviewSseEvent[] | undefined): number => {
    if (!Array.isArray(events) || events.length === 0) {
      return 0;
    }
    for (const ev of events) {
      if (signal?.aborted) {
        throw createAbortError();
      }
      const evType = dispatchReviewEvent(ev, handlers);
      if (evType === "done") {
        sawDone = true;
      } else if (evType === "cancelled") {
        sawCancelled = true;
      } else if (evType === "error") {
        sawError = true;
      }
    }
    return events.length;
  };

  dispatchBatch(started.events);

  if (started.done || sawDone || sawError) {
    if (!sawDone && !sawError) {
      if (started.status === "failed") {
        handlers.onError?.({
          type: "error",
          detail: started.message || "审校失败",
        });
      } else {
        const isCancelled = sawCancelled || started.status === "cancelled";
        if (isCancelled && !sawCancelled) {
          handlers.onCancelled?.({
            type: "cancelled",
            stage: started.stage || "cancelled",
            percent: started.percent ?? 0,
          });
        }
        handlers.onDone?.({
          type: "done",
          session_id: started.session_id || sessionId,
          status: (started.status || (isCancelled ? "cancelled" : "reviewed")) as SessionStatus,
          cancelled: isCancelled,
          total_issues: 0,
          failed_chunks: [],
        });
      }
    }
    return;
  }

  const jobId = started.job_id;
  let cursor =
    typeof started.next_cursor === "number"
      ? started.next_cursor
      : (started.events?.length ?? 0);
  let pollStep = 0;

  while (true) {
    const delayMs = POLL_INTERVALS_MS[Math.min(pollStep, POLL_INTERVALS_MS.length - 1)];
    await sleepWithSignal(delayMs, signal);

    let status: ReviewStatusResponse;
    try {
      status = await apiClient.getReviewStatus(sessionId, jobId, cursor, signal);
    } catch (err) {
      if (isAbortError(err, signal)) {
        throw toAbortError(err);
      }
      throw err;
    }

    if (signal?.aborted) {
      throw createAbortError();
    }

    const dispatchedCount = dispatchBatch(status.events);
    if (typeof status.next_cursor === "number" && status.next_cursor > cursor) {
      cursor = status.next_cursor;
    } else if (dispatchedCount > 0) {
      cursor += dispatchedCount;
    }

    if (status.done || sawDone || sawError) {
      if (!sawDone && !sawError) {
        if (status.status === "failed") {
          handlers.onError?.({
            type: "error",
            detail: status.error_detail || status.message || "审校失败",
          });
        } else {
          const isCancelled = Boolean(
            status.cancelled || sawCancelled || status.status === "cancelled"
          );
          if (isCancelled && !sawCancelled) {
            handlers.onCancelled?.({
              type: "cancelled",
              stage: status.stage || "cancelled",
              percent: status.percent ?? 0,
              completed: status.completed,
              total: status.total,
            });
          }
          handlers.onDone?.({
            type: "done",
            session_id: status.session_id || sessionId,
            status: (status.status || (isCancelled ? "cancelled" : "reviewed")) as SessionStatus,
            cancelled: isCancelled,
            total_issues: status.total_issues ?? 0,
            failed_chunks: status.failed_chunks ?? [],
          });
        }
      }
      return;
    }

    if (dispatchedCount > 0) {
      pollStep = 0;
    } else {
      pollStep = Math.min(pollStep + 1, POLL_INTERVALS_MS.length - 1);
    }
  }
}

export interface DownloadedFile {
  blob: Blob;
  filename: string;
}

export function getPreviewDocxUrl(sessionId: string): string {
  return `${API_BASE}/sessions/${encodeURIComponent(sessionId)}/preview.docx`;
}

export function getPreviewPdfUrl(sessionId: string): string {
  return `${API_BASE}/sessions/${encodeURIComponent(sessionId)}/preview.pdf`;
}

export function getMediaUrl(sessionId: string, mediaName: string): string {
  return `${API_BASE}/sessions/${encodeURIComponent(sessionId)}/media/${encodeURIComponent(mediaName)}`;
}

export const apiClient = {
  // -------------------------------------------------------------------------
  // System
  // -------------------------------------------------------------------------
  getHealth(): Promise<RuntimeStatus> {
    return requestJson<RuntimeStatus>("/health");
  },

  // -------------------------------------------------------------------------
  // Sessions & Review
  // -------------------------------------------------------------------------
  uploadSession(file: File, profileId = "default"): Promise<SessionUploadResponse> {
    const form = new FormData();
    form.append("file", file);
    form.append("profile_id", profileId);
    return requestJson<SessionUploadResponse>("/sessions/upload", {
      method: "POST",
      body: form,
    });
  },

  listSessions(): Promise<SessionSummary[]> {
    return requestJson<SessionSummary[]>("/sessions");
  },

  getSession(sessionId: string): Promise<SessionDetail> {
    return requestJson<SessionDetail>(`/sessions/${encodeURIComponent(sessionId)}`);
  },

  startReview(
    sessionId: string,
    payload: ReviewStreamRequest = {},
    signal?: AbortSignal
  ): Promise<ReviewStartResponse> {
    return requestJson<ReviewStartResponse>(
      `/sessions/${encodeURIComponent(sessionId)}/review/start`,
      {
        method: "POST",
        body: JSON.stringify(payload ?? {}),
        signal,
      }
    );
  },

  getReviewStatus(
    sessionId: string,
    jobId?: string | null,
    after = 0,
    signal?: AbortSignal
  ): Promise<ReviewStatusResponse> {
    return requestJson<ReviewStatusResponse>(
      `/sessions/${encodeURIComponent(sessionId)}/review/status${buildQuery({
        job_id: jobId,
        after,
      })}`,
      {
        method: "GET",
        signal,
      }
    );
  },

  async streamReview(
    sessionId: string,
    payload: ReviewStreamRequest,
    handlers: ReviewStreamHandlers,
    signal: AbortSignal
  ): Promise<void> {
    if (signal?.aborted) {
      throw createAbortError();
    }

    if (sseFallbackLatched) {
      await pollReview(sessionId, payload, handlers, signal);
      return;
    }

    let response: Response;
    try {
      response = await fetch(
        `${API_BASE}/sessions/${encodeURIComponent(sessionId)}/review/stream`,
        {
          method: "POST",
          headers: {
            "Content-Type": "application/json",
            Accept: "text/event-stream",
          },
          body: JSON.stringify(payload ?? {}),
          signal,
        }
      );
    } catch (err) {
      if (isAbortError(err, signal)) {
        throw toAbortError(err);
      }
      sseFallbackLatched = true;
      await pollReview(sessionId, payload, handlers, signal);
      return;
    }

    if (signal?.aborted) {
      if (response.body) {
        void response.body.cancel().catch(() => {
          // Ignore stream cancel errors on abort.
        });
      }
      throw createAbortError();
    }

    if (!response.ok) {
      if (isWordCheckApiResponse(response)) {
        throw new ApiError(response.status, await parseErrorDetail(response));
      }
      sseFallbackLatched = true;
      await pollReview(sessionId, payload, handlers, signal);
      return;
    }

    if (!isEventStreamResponse(response) || !response.body) {
      if (response.body) {
        void response.body.cancel().catch(() => {
          // Ignore stream cancel errors during fallback.
        });
      }
      sseFallbackLatched = true;
      await pollReview(sessionId, payload, handlers, signal);
      return;
    }

    const reader = response.body.getReader();
    const decoder = new TextDecoder("utf-8");
    let buffer = "";
    let sawTerminal = false;
    let streamFailedWithNonAbortError = false;

    const onAbort = () => {
      void reader.cancel().catch(() => {
        // Ignore stream cancel errors on abort.
      });
    };
    signal?.addEventListener("abort", onAbort, { once: true });

    const dispatchFrame = (rawFrame: string) => {
      if (signal?.aborted) {
        throw createAbortError();
      }
      const evType = dispatchSseFrame(rawFrame, handlers);
      if (evType === "done" || evType === "cancelled" || evType === "error") {
        sawTerminal = true;
      }
    };

    const drainFrames = (flushFinal: boolean) => {
      const normalized = buffer.replace(/\r\n/g, "\n");
      const parts = normalized.split("\n\n");
      if (flushFinal) {
        buffer = "";
        for (const frame of parts) {
          if (frame.trim()) {
            dispatchFrame(frame);
          }
        }
        return;
      }
      buffer = parts.pop() ?? "";
      for (const frame of parts) {
        if (frame.trim()) {
          dispatchFrame(frame);
        }
      }
    };

    try {
      while (true) {
        if (signal?.aborted) {
          throw createAbortError();
        }
        let readResult: ReadableStreamReadResult<Uint8Array>;
        try {
          readResult = await reader.read();
        } catch (err) {
          if (isAbortError(err, signal)) {
            throw toAbortError(err);
          }
          if (sawTerminal) {
            return;
          }
          streamFailedWithNonAbortError = true;
          break;
        }
        if (signal?.aborted) {
          throw createAbortError();
        }
        if (readResult.done) {
          buffer += decoder.decode();
          drainFrames(true);
          break;
        }
        buffer += decoder.decode(readResult.value, { stream: true });
        drainFrames(false);
      }
    } finally {
      signal?.removeEventListener("abort", onAbort);
      try {
        reader.releaseLock();
      } catch {
        // Ignore lock release errors on aborted streams.
      }
    }

    if (signal?.aborted) {
      throw createAbortError();
    }

    if (streamFailedWithNonAbortError || !sawTerminal) {
      sseFallbackLatched = true;
      await pollReview(sessionId, payload, handlers, signal);
    }
  },

  cancelReview(sessionId: string): Promise<CancelReviewResponse> {
    return requestJson<CancelReviewResponse>(
      `/sessions/${encodeURIComponent(sessionId)}/review/cancel`,
      { method: "POST" }
    );
  },

  previewDesensitization(sessionId: string): Promise<DesensitizePreviewResponse> {
    return requestJson<DesensitizePreviewResponse>(
      `/sessions/${encodeURIComponent(sessionId)}/desensitize-preview`,
      { method: "POST" }
    );
  },

  acceptIssue(
    sessionId: string,
    issueId: string,
    payload: AcceptIssueRequest = {}
  ): Promise<AcceptIssueResponse> {
    return requestJson<AcceptIssueResponse>(
      `/sessions/${encodeURIComponent(sessionId)}/issues/${encodeURIComponent(issueId)}/accept`,
      {
        method: "POST",
        body: JSON.stringify(payload),
      }
    );
  },

  ignoreIssue(sessionId: string, issueId: string): Promise<IgnoreIssueResponse> {
    return requestJson<IgnoreIssueResponse>(
      `/sessions/${encodeURIComponent(sessionId)}/issues/${encodeURIComponent(issueId)}/ignore`,
      {
        method: "POST",
        body: JSON.stringify({}),
      }
    );
  },

  whitelistIssue(
    sessionId: string,
    issueId: string,
    payload: WhitelistIssueRequest = {}
  ): Promise<WhitelistIssueResponse> {
    return requestJson<WhitelistIssueResponse>(
      `/sessions/${encodeURIComponent(sessionId)}/issues/${encodeURIComponent(issueId)}/whitelist`,
      {
        method: "POST",
        body: JSON.stringify(payload),
      }
    );
  },

  batchAccept(
    sessionId: string,
    payload: BatchAcceptRequest = {}
  ): Promise<BatchAcceptResponse> {
    return requestJson<BatchAcceptResponse>(
      `/sessions/${encodeURIComponent(sessionId)}/issues/batch-accept`,
      {
        method: "POST",
        body: JSON.stringify(payload),
      }
    );
  },

  editBlock(sessionId: string, blockId: string, text: string): Promise<EditBlockResponse> {
    return requestJson<EditBlockResponse>(
      `/sessions/${encodeURIComponent(sessionId)}/blocks/${encodeURIComponent(blockId)}`,
      {
        method: "PATCH",
        body: JSON.stringify({ text }),
      }
    );
  },

  recheckBlock(sessionId: string, blockId: string): Promise<RecheckBlockResponse> {
    return requestJson<RecheckBlockResponse>(
      `/sessions/${encodeURIComponent(sessionId)}/blocks/${encodeURIComponent(blockId)}/recheck`,
      { method: "POST" }
    );
  },

  undoSession(sessionId: string): Promise<UndoRedoResponse> {
    return requestJson<UndoRedoResponse>(
      `/sessions/${encodeURIComponent(sessionId)}/undo`,
      { method: "POST" }
    );
  },

  redoSession(sessionId: string): Promise<UndoRedoResponse> {
    return requestJson<UndoRedoResponse>(
      `/sessions/${encodeURIComponent(sessionId)}/redo`,
      { method: "POST" }
    );
  },

  getExportUrl(sessionId: string, mode: ExportMode): string {
    return `${API_BASE}/sessions/${encodeURIComponent(sessionId)}/export${buildQuery({ mode })}`;
  },

  getPreviewDocxUrl(sessionId: string): string {
    return getPreviewDocxUrl(sessionId);
  },

  getPreviewPdfUrl(sessionId: string): string {
    return getPreviewPdfUrl(sessionId);
  },

  getMediaUrl(sessionId: string, mediaName: string): string {
    return getMediaUrl(sessionId, mediaName);
  },

  async exportSession(sessionId: string, mode: ExportMode): Promise<DownloadedFile> {
    const response = await fetch(this.getExportUrl(sessionId, mode));
    if (!response.ok) {
      throw new ApiError(response.status, await parseErrorDetail(response));
    }
    const blob = await response.blob();
    const filename = parseFilenameFromDisposition(
      response.headers.get("content-disposition"),
      `export_${mode}`
    );
    return { blob, filename };
  },

  // -------------------------------------------------------------------------
  // Corpus & Lexicon
  // -------------------------------------------------------------------------
  listTags(): Promise<LexiconTag[]> {
    return requestJson<LexiconTag[]>("/corpus/tags");
  },

  createTag(payload: CreateTagRequest): Promise<LexiconTag> {
    return requestJson<LexiconTag>("/corpus/tags", {
      method: "POST",
      body: JSON.stringify(payload),
    });
  },

  deleteTag(tagId: string): Promise<{ deleted: boolean; tag_id: string }> {
    return requestJson<{ deleted: boolean; tag_id: string }>(
      `/corpus/tags/${encodeURIComponent(tagId)}`,
      { method: "DELETE" }
    );
  },

  ingestCorpus(
    files: File[],
    options: { tag_id?: string; min_freq?: number } = {}
  ): Promise<CorpusIngestResponse> {
    const form = new FormData();
    form.append("tag_id", options.tag_id ?? "global");
    form.append("min_freq", String(options.min_freq ?? 2));
    for (const file of files) {
      form.append("files", file);
    }
    return requestJson<CorpusIngestResponse>("/corpus/ingest", {
      method: "POST",
      body: form,
    });
  },

  listCorpusDocuments(tagId?: string): Promise<CorpusDocument[]> {
    return requestJson<CorpusDocument[]>(
      `/corpus/documents${buildQuery({ tag_id: tagId })}`
    );
  },

  listTerms(params?: {
    tag_id?: string;
    term_type?: string;
    q?: string;
    active_only?: boolean;
  }): Promise<LexiconTerm[]> {
    return requestJson<LexiconTerm[]>(
      `/corpus/terms${buildQuery({
        tag_id: params?.tag_id,
        term_type: params?.term_type,
        q: params?.q,
        active_only: params?.active_only,
      })}`
    );
  },

  upsertTerm(payload: UpsertTermRequest): Promise<LexiconTerm> {
    return requestJson<LexiconTerm>("/corpus/terms", {
      method: "POST",
      body: JSON.stringify(payload),
    });
  },

  deleteTerm(termId: string): Promise<{ deleted: boolean; term_id: string }> {
    return requestJson<{ deleted: boolean; term_id: string }>(
      `/corpus/terms/${encodeURIComponent(termId)}`,
      { method: "DELETE" }
    );
  },

  listConfusions(params?: {
    tag_id?: string;
    rule_kind?: string;
    q?: string;
    active_only?: boolean;
  }): Promise<ConfusionRule[]> {
    return requestJson<ConfusionRule[]>(
      `/corpus/confusions${buildQuery({
        tag_id: params?.tag_id,
        rule_kind: params?.rule_kind,
        q: params?.q,
        active_only: params?.active_only,
      })}`
    );
  },

  upsertConfusion(payload: UpsertConfusionRequest): Promise<ConfusionRule> {
    return requestJson<ConfusionRule>("/corpus/confusions", {
      method: "POST",
      body: JSON.stringify(payload),
    });
  },

  deleteConfusion(ruleId: string): Promise<{ deleted: boolean; rule_id: string }> {
    return requestJson<{ deleted: boolean; rule_id: string }>(
      `/corpus/confusions/${encodeURIComponent(ruleId)}`,
      { method: "DELETE" }
    );
  },

  listCollocations(params?: {
    tag_id?: string;
    limit?: number;
  }): Promise<TermCollocation[]> {
    return requestJson<TermCollocation[]>(
      `/corpus/collocations${buildQuery({
        tag_id: params?.tag_id,
        limit: params?.limit,
      })}`
    );
  },

  importCorpusJson(payload: CorpusImportRequest): Promise<CorpusImportResponse> {
    return requestJson<CorpusImportResponse>("/corpus/import", {
      method: "POST",
      body: JSON.stringify(payload),
    });
  },

  importCorpusFile(
    file: File,
    options: { kind?: CorpusKind; format?: CorpusDataFormat; tag_id?: string } = {}
  ): Promise<CorpusImportResponse> {
    const form = new FormData();
    form.append("file", file);
    if (options.kind) {
      form.append("kind", options.kind);
    }
    if (options.format) {
      form.append("format", options.format);
    }
    if (options.tag_id) {
      form.append("tag_id", options.tag_id);
    }
    return requestJson<CorpusImportResponse>("/corpus/import", {
      method: "POST",
      body: form,
    });
  },

  getCorpusExportUrl(params?: {
    kind?: CorpusKind;
    format?: CorpusDataFormat;
    tag_id?: string;
  }): string {
    return `${API_BASE}/corpus/export${buildQuery({
      kind: params?.kind,
      format: params?.format,
      tag_id: params?.tag_id,
    })}`;
  },

  async exportCorpus(params?: {
    kind?: CorpusKind;
    format?: CorpusDataFormat;
    tag_id?: string;
  }): Promise<DownloadedFile> {
    const response = await fetch(this.getCorpusExportUrl(params));
    if (!response.ok) {
      throw new ApiError(response.status, await parseErrorDetail(response));
    }
    const blob = await response.blob();
    const filename = parseFilenameFromDisposition(
      response.headers.get("content-disposition"),
      `corpus_${params?.kind ?? "terms"}.${params?.format ?? "csv"}`
    );
    return { blob, filename };
  },

  // -------------------------------------------------------------------------
  // Profiles & Desensitization
  // -------------------------------------------------------------------------
  listProfiles(): Promise<ReviewProfile[]> {
    return requestJson<ReviewProfile[]>("/profiles");
  },

  getProfile(profileId: string): Promise<ReviewProfile> {
    return requestJson<ReviewProfile>(`/profiles/${encodeURIComponent(profileId)}`);
  },

  createProfile(payload: CreateProfileRequest): Promise<ReviewProfile> {
    return requestJson<ReviewProfile>("/profiles", {
      method: "POST",
      body: JSON.stringify(payload),
    });
  },

  updateProfile(profileId: string, payload: UpdateProfileRequest): Promise<ReviewProfile> {
    return requestJson<ReviewProfile>(`/profiles/${encodeURIComponent(profileId)}`, {
      method: "PUT",
      body: JSON.stringify(payload),
    });
  },

  deleteProfile(profileId: string): Promise<{ deleted: boolean; profile_id: string }> {
    return requestJson<{ deleted: boolean; profile_id: string }>(
      `/profiles/${encodeURIComponent(profileId)}`,
      { method: "DELETE" }
    );
  },

  listDesensitizeRules(activeOnly = false): Promise<DesensitizeRule[]> {
    return requestJson<DesensitizeRule[]>(
      `/desensitize-rules${buildQuery({ active_only: activeOnly || undefined })}`
    );
  },

  createDesensitizeRule(payload: CreateDesensitizeRuleRequest): Promise<DesensitizeRule> {
    return requestJson<DesensitizeRule>("/desensitize-rules", {
      method: "POST",
      body: JSON.stringify(payload),
    });
  },

  updateDesensitizeRule(
    ruleId: string,
    payload: UpdateDesensitizeRuleRequest
  ): Promise<DesensitizeRule> {
    return requestJson<DesensitizeRule>(`/desensitize-rules/${encodeURIComponent(ruleId)}`, {
      method: "PUT",
      body: JSON.stringify(payload),
    });
  },

  deleteDesensitizeRule(ruleId: string): Promise<{ deleted: boolean; rule_id: string }> {
    return requestJson<{ deleted: boolean; rule_id: string }>(
      `/desensitize-rules/${encodeURIComponent(ruleId)}`,
      { method: "DELETE" }
    );
  },

  testDesensitizeRules(payload: TestDesensitizeRequest): Promise<TestDesensitizeResponse> {
    return requestJson<TestDesensitizeResponse>("/desensitize-rules/test", {
      method: "POST",
      body: JSON.stringify(payload),
    });
  },

  // -------------------------------------------------------------------------
  // Settings / LLM Endpoints
  // -------------------------------------------------------------------------
  listEndpoints(): Promise<LlmEndpoint[]> {
    return requestJson<LlmEndpoint[]>("/settings/endpoints");
  },

  createEndpoint(payload: CreateEndpointRequest): Promise<LlmEndpoint> {
    return requestJson<LlmEndpoint>("/settings/endpoints", {
      method: "POST",
      body: JSON.stringify(payload),
    });
  },

  updateEndpoint(endpointId: string, payload: UpdateEndpointRequest): Promise<LlmEndpoint> {
    return requestJson<LlmEndpoint>(`/settings/endpoints/${encodeURIComponent(endpointId)}`, {
      method: "PUT",
      body: JSON.stringify(payload),
    });
  },

  deleteEndpoint(endpointId: string): Promise<{ deleted: boolean; id: string }> {
    return requestJson<{ deleted: boolean; id: string }>(
      `/settings/endpoints/${encodeURIComponent(endpointId)}`,
      { method: "DELETE" }
    );
  },

  testEndpoint(endpointId: string): Promise<EndpointTestResponse> {
    return requestJson<EndpointTestResponse>(
      `/settings/endpoints/${encodeURIComponent(endpointId)}/test`,
      { method: "POST" }
    );
  },
};
