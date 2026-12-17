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
  ReviewStreamHandlers,
  ReviewStreamRequest,
  RuntimeStatus,
  SessionDetail,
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

function dispatchSseFrame(rawFrame: string, handlers: ReviewStreamHandlers): void {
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
    return;
  }

  const rawData = dataLines.join("\n");
  let parsed: ReviewSseEvent;
  try {
    parsed = JSON.parse(rawData) as ReviewSseEvent;
  } catch {
    return;
  }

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
}

export interface DownloadedFile {
  blob: Blob;
  filename: string;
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

  async streamReview(
    sessionId: string,
    payload: ReviewStreamRequest,
    handlers: ReviewStreamHandlers,
    signal: AbortSignal
  ): Promise<void> {
    const response = await fetch(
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

    if (!response.ok) {
      throw new ApiError(response.status, await parseErrorDetail(response));
    }

    if (!response.body) {
      return;
    }

    const reader = response.body.getReader();
    const decoder = new TextDecoder("utf-8");
    let buffer = "";

    const drainFrames = (flushFinal: boolean) => {
      const normalized = buffer.replace(/\r\n/g, "\n");
      const parts = normalized.split("\n\n");
      if (flushFinal) {
        buffer = "";
        for (const frame of parts) {
          if (frame.trim()) {
            dispatchSseFrame(frame, handlers);
          }
        }
        return;
      }
      buffer = parts.pop() ?? "";
      for (const frame of parts) {
        if (frame.trim()) {
          dispatchSseFrame(frame, handlers);
        }
      }
    };

    try {
      while (true) {
        const { done, value } = await reader.read();
        if (done) {
          buffer += decoder.decode();
          drainFrames(true);
          break;
        }
        buffer += decoder.decode(value, { stream: true });
        drainFrames(false);
      }
    } finally {
      try {
        reader.releaseLock();
      } catch {
        // Ignore lock release errors on aborted streams.
      }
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
