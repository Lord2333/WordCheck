import { act, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import {
  ApiError,
  __resetSseFallbackForTests,
  apiClient,
  getMediaUrl,
  getPreviewDocxUrl,
  getPreviewPdfUrl,
} from "../api/client";
import type {
  DesensitizePreviewResponse,
  LlmEndpoint,
  LexiconTag,
  ReviewProfile,
  RuntimeStatus,
  SessionDetail,
} from "../api/types";
import type { DocxOriginalPaneProps } from "../components/DocxOriginalPane";
import type { PdfPreviewPaneProps } from "../components/PdfPreviewPane";

vi.mock("../components/DocxOriginalPane", () => ({
  DocxOriginalPane: (props: DocxOriginalPaneProps) => (
    <div
      data-testid="mock-docx-original-pane"
      data-session-id={props.sessionId}
      data-edit-cursor={props.editCursor !== undefined ? String(props.editCursor) : ""}
      data-selected-issue-id={props.selectedIssueId ?? ""}
    >
      <span>原版纸面预览组件 ({props.sessionId})</span>
      {props.onFallbackToSimplified && (
        <button type="button" onClick={props.onFallbackToSimplified}>
          原版渲染失败降级
        </button>
      )}
    </div>
  ),
}));

vi.mock("../components/PdfPreviewPane", () => ({
  PdfPreviewPane: (props: PdfPreviewPaneProps) => (
    <div
      data-testid="mock-pdf-preview-pane"
      data-session-id={props.sessionId}
      data-is-native-pdf={String(Boolean(props.isNativePdf))}
      data-edit-cursor={props.editCursor !== undefined ? String(props.editCursor) : ""}
      data-initial-page={props.initialPage !== undefined ? String(props.initialPage) : ""}
    >
      <span>{props.isNativePdf ? "原版 PDF 预览组件" : "1:1 打印版 PDF 预览组件"}</span>
      {props.onFallbackToSimplified && (
        <button type="button" onClick={props.onFallbackToSimplified}>
          PDF渲染失败降级
        </button>
      )}
    </div>
  ),
}));

import { WorkbenchPage } from "../pages/WorkbenchPage";

function buildSessionDetail(overrides: Partial<SessionDetail> = {}): SessionDetail {
  return {
    id: "sess_1",
    title: "技术方案报告",
    filename: "技术方案报告.docx",
    file_format: "docx",
    profile_id: "default",
    mode: "offline",
    status: "reviewed",
    has_tracked_changes: false,
    warnings: [],
    tables: [],
    blocks: [
      {
        block_id: "b0",
        block_type: "heading",
        order_index: 0,
        heading_level: 1,
        auto_number_prefix: "1.1",
        original_text: "系统总体架构",
        text: "系统总体架构",
        editable: true,
        protected_spans: [],
        source_meta: { para_idx: 0 },
        page_number: null,
      },
      {
        block_id: "b1",
        block_type: "paragraph",
        order_index: 1,
        heading_level: null,
        auto_number_prefix: null,
        original_text: "核心组健达到500Mpa。",
        text: "核心组健达到500Mpa。",
        editable: true,
        protected_spans: [],
        source_meta: { para_idx: 1 },
        page_number: null,
      },
    ],
    issues: [
      {
        issue_id: "iss_1",
        session_id: "sess_1",
        block_id: "b1",
        start_offset: 2,
        end_offset: 4,
        orig_start_offset: 2,
        orig_end_offset: 4,
        original_text: "组健",
        suggested_text: "组件",
        category: "typo",
        severity: "error",
        source: "lexicon",
        reason: "专业术语错别字：应为“组件”",
        status: "pending",
        is_paragraph_level: false,
        confidence: 0.96,
        rule_code: "lexicon_typo",
      },
    ],
    can_undo: false,
    can_redo: false,
    edit_cursor: 0,
    failed_chunks: [],
    created_at: "2026-12-17T00:00:00Z",
    updated_at: "2026-12-17T00:00:00Z",
    ...overrides,
  };
}

const DEFAULT_PROFILES: ReviewProfile[] = [
  {
    id: "default",
    name: "通用技术报告",
    description: "默认规则包",
    enabled_rules: {
      numbering_and_refs: true,
      term_consistency: true,
      undefined_acronym: false,
      unit_casing: true,
      punctuation_and_width: true,
    },
    llm_system_prompt: "",
    llm_checklist: [],
    is_default: true,
    tag_ids: ["global"],
    primary_tag_id: "global",
    created_at: "2026-12-17T00:00:00Z",
    updated_at: "2026-12-17T00:00:00Z",
  },
];

const DEFAULT_TAGS: LexiconTag[] = [
  {
    id: "global",
    name: "全局通用",
    description: "内置全局词库",
    is_builtin_global: true,
    created_at: "2026-12-17T00:00:00Z",
  },
];

const DEFAULT_ENDPOINTS: LlmEndpoint[] = [
  {
    id: "ep_local",
    name: "本地 Ollama",
    base_url: "http://127.0.0.1:11434/v1",
    api_key_masked: "",
    model: "qwen2.5:14b",
    temperature: 0.1,
    max_chunk_chars: 3000,
    concurrency: 2,
    timeout_sec: 60,
    is_default: true,
    created_at: "2026-12-17T00:00:00Z",
    updated_at: "2026-12-17T00:00:00Z",
  },
];

const OFFLINE_LOCKED_STATUS: RuntimeStatus = {
  status: "ok",
  version: "1.1.1",
  offline_only: true,
  lan_llm_only: false,
  max_upload_bytes: 20 * 1024 * 1024,
};

const STANDARD_STATUS: RuntimeStatus = {
  status: "ok",
  version: "1.1.1",
  offline_only: false,
  lan_llm_only: false,
  max_upload_bytes: 20 * 1024 * 1024,
};

describe("WorkbenchPage", () => {
  beforeEach(() => {
    vi.restoreAllMocks();
    vi.spyOn(apiClient, "listProfiles").mockResolvedValue(DEFAULT_PROFILES);
    vi.spyOn(apiClient, "listTags").mockResolvedValue(DEFAULT_TAGS);
    vi.spyOn(apiClient, "listEndpoints").mockResolvedValue(DEFAULT_ENDPOINTS);
  });

  afterEach(() => {
    vi.restoreAllMocks();
  });

  it("locates left block on right card click, applies accept and undo, and enforces offline_only lock", async () => {
    const user = userEvent.setup();
    const scrollMock = vi.fn();
    Element.prototype.scrollIntoView = scrollMock;

    const initialSession = buildSessionDetail();
    const getSessionSpy = vi
      .spyOn(apiClient, "getSession")
      .mockResolvedValue(initialSession);

    const acceptedBlock = {
      ...initialSession.blocks[1],
      text: "核心组件达到500Mpa。",
    };
    const acceptedIssue = {
      ...initialSession.issues[0],
      status: "accepted" as const,
    };

    const acceptSpy = vi.spyOn(apiClient, "acceptIssue").mockResolvedValue({
      session_id: "sess_1",
      issue: acceptedIssue,
      block: acceptedBlock,
      block_issues: [acceptedIssue],
      edit_op: {
        op_id: "op_1",
        session_id: "sess_1",
        block_id: "b1",
        before_text: "核心组健达到500Mpa。",
        after_text: "核心组件达到500Mpa。",
        edit_start: 2,
        edit_end: 4,
        new_text: "组件",
        before_protected_spans: [],
        after_protected_spans: [],
        issue_snapshots_before: [],
        issue_snapshots_after: [],
        trigger_issue_id: "iss_1",
        created_at: "2026-12-17T00:01:00Z",
      },
      edit_cursor: 1,
      can_undo: true,
      can_redo: false,
      feedback: null,
    });

    const undoSpy = vi.spyOn(apiClient, "undoSession").mockResolvedValue({
      session_id: "sess_1",
      applied: true,
      op_id: "op_1",
      block: initialSession.blocks[1],
      block_issues: [initialSession.issues[0]],
      edit_cursor: 0,
      can_undo: false,
      can_redo: true,
    });

    render(
      <WorkbenchPage
        runtimeStatus={OFFLINE_LOCKED_STATUS}
        activeSessionId="sess_1"
        onSessionChange={vi.fn()}
      />
    );

    await waitFor(() => {
      expect(getSessionSpy).toHaveBeenCalledWith("sess_1");
    });

    // .docx defaults to 原版纸面; switch to 精简审校 to test simplified-pane DOM interactions
    expect(await screen.findByTestId("mock-docx-original-pane")).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "精简审校" }));

    // Auto-numbered heading prefix renders in left document pane
    expect(await screen.findByText("1.1")).toBeInTheDocument();
    expect(screen.getByText("系统总体架构")).toBeInTheDocument();

    // Hybrid mode toggle is strictly disabled when offline_only=true
    const hybridBtn = screen.getByRole("button", { name: /离线\+大模型/ });
    expect(hybridBtn).toBeDisabled();

    // Clicking right-pane issue card locates and scrolls to left block
    const issueCard = screen.getByTestId("issue-card-iss_1");
    await user.click(issueCard);
    expect(scrollMock).toHaveBeenCalled();

    // Clicking [替换/采纳] invokes acceptIssue and updates document text + enables Undo
    const acceptBtn = within(issueCard).getByRole("button", { name: /替换\/采纳/ });
    await user.click(acceptBtn);
    await waitFor(() => {
      expect(acceptSpy).toHaveBeenCalledWith("sess_1", "iss_1", {
        remember_rule: false,
        target_tag_id: "global",
      });
    });

    expect(await screen.findByText(/核心组件达到500Mpa/)).toBeInTheDocument();

    // Clicking [撤销] invokes undoSession and restores original text and highlight span
    const undoBtn = screen.getByRole("button", { name: /撤销/ });
    expect(undoBtn).toBeEnabled();
    await user.click(undoBtn);
    await waitFor(() => {
      expect(undoSpy).toHaveBeenCalledWith("sess_1");
    });

    const restoredSpan = await screen.findByTestId("highlight-span-b1-iss_1");
    expect(restoredSpan).toHaveTextContent("组健");
  });

  it("supports inline quick-action popover, read-only edit warning, block recheck, and structured table rendering", async () => {
    const user = userEvent.setup();
    Element.prototype.scrollIntoView = vi.fn();

    const sessionWithTableAndReadOnly = buildSessionDetail({
      has_tracked_changes: true,
      warnings: ["文档包含未合并的修订痕迹，相关段落已设为只读。"],
      tables: [
        {
          table_idx: 0,
          rows: 1,
          cols: 2,
          cells: [
            { row_idx: 0, col_idx: 0, row_span: 1, col_span: 1, block_ids: ["t0"] },
            { row_idx: 0, col_idx: 1, row_span: 1, col_span: 1, block_ids: ["t1"] },
          ],
        },
      ],
      blocks: [
        ...buildSessionDetail().blocks,
        {
          block_id: "b_ro",
          block_type: "paragraph",
          order_index: 2,
          heading_level: null,
          auto_number_prefix: null,
          original_text: "含修订只读段落。",
          text: "含修订只读段落。",
          editable: false,
          protected_spans: [],
          source_meta: { para_idx: 2 },
          page_number: null,
        },
        {
          block_id: "t0",
          block_type: "table_cell",
          order_index: 3,
          heading_level: null,
          auto_number_prefix: null,
          original_text: "指标名称",
          text: "指标名称",
          editable: true,
          protected_spans: [],
          source_meta: { table_idx: 0, row_idx: 0, col_idx: 0, para_idx: 0 },
          page_number: null,
        },
        {
          block_id: "t1",
          block_type: "table_cell",
          order_index: 4,
          heading_level: null,
          auto_number_prefix: null,
          original_text: "峰值功率",
          text: "峰值功率",
          editable: true,
          protected_spans: [],
          source_meta: { table_idx: 0, row_idx: 0, col_idx: 1, para_idx: 0 },
          page_number: null,
        },
      ],
      issues: [
        ...buildSessionDetail().issues,
        {
          issue_id: "iss_sup",
          session_id: "sess_1",
          block_id: "b1",
          start_offset: 6,
          end_offset: 9,
          orig_start_offset: 6,
          orig_end_offset: 9,
          original_text: "Mpa",
          suggested_text: "MPa",
          category: "unit_casing",
          severity: "warning",
          source: "hard_rule",
          reason: "单位大小写应为 MPa",
          status: "superseded",
          is_paragraph_level: false,
          confidence: 0.95,
          rule_code: "unit_casing",
        },
      ],
    });

    vi.spyOn(apiClient, "getSession").mockResolvedValue(sessionWithTableAndReadOnly);
    const ignoreSpy = vi.spyOn(apiClient, "ignoreIssue").mockResolvedValue({
      session_id: "sess_1",
      issue: { ...sessionWithTableAndReadOnly.issues[0], status: "ignored" },
      feedback: null,
    });
    const recheckSpy = vi.spyOn(apiClient, "recheckBlock").mockResolvedValue({
      session_id: "sess_1",
      block_id: "b1",
      block_issues: [sessionWithTableAndReadOnly.issues[0]],
    });

    render(
      <WorkbenchPage
        runtimeStatus={STANDARD_STATUS}
        activeSessionId="sess_1"
        onSessionChange={vi.fn()}
      />
    );

    // Switch from default 原版纸面 to 精简审校 for simplified DOM assertions
    await screen.findByTestId("mock-docx-original-pane");
    await user.click(screen.getByRole("button", { name: "精简审校" }));

    // Tracked changes warning banner & structured table cells render
    expect(
      await screen.findByText(/文档包含未合并的修订痕迹/)
    ).toBeInTheDocument();
    expect(screen.getByText("指标名称")).toBeInTheDocument();
    expect(screen.getByText("峰值功率")).toBeInTheDocument();

    // Clicking highlighted span opens quick-action popover and supports Ignore
    const highlightSpan = screen.getByTestId("highlight-span-b1-iss_1");
    await user.click(highlightSpan);
    const popover = await screen.findByTestId("quick-action-popover");
    await user.click(within(popover).getByRole("button", { name: /忽略/ }));
    await waitFor(() => {
      expect(ignoreSpy).toHaveBeenCalledWith("sess_1", "iss_1");
    });

    // Double-clicking a read-only block displays a gentle read-only notice
    const roBlock = screen.getByTestId("doc-block-b_ro");
    await user.dblClick(roBlock);
    expect(await within(roBlock).findByText(/该段落为只读状态/)).toBeInTheDocument();

    // Superseded block shows "重新检验该段" button and calls recheckBlock
    const recheckBtn = screen.getByRole("button", { name: /重新检验该段/ });
    await user.click(recheckBtn);
    await waitFor(() => {
      expect(recheckSpy).toHaveBeenCalledWith("sess_1", "b1");
    });
  });

  it("opens DesensitizePreviewModal, retries failed chunks, and disables docx exports on txt sessions", async () => {
    const user = userEvent.setup();
    Element.prototype.scrollIntoView = vi.fn();

    const txtSessionWithFailures = buildSessionDetail({
      filename: "notes.txt",
      file_format: "txt",
      mode: "hybrid",
      status: "partial_failed",
      failed_chunks: [
        { chunk_index: 2, block_ids: ["b1"], error: "upstream timeout" },
      ],
    });

    vi.spyOn(apiClient, "getSession").mockResolvedValue(txtSessionWithFailures);

    const previewData: DesensitizePreviewResponse = {
      session_id: "sess_1",
      items: [
        {
          block_id: "b1",
          original_text: "星辰科技主机 10.20.30.40 正常。",
          masked_text: "[[CLIENT_01]]主机 [[IP_01]] 正常。",
          changed: true,
        },
      ],
      mappings: [
        { placeholder: "[[CLIENT_01]]", original: "星辰科技", category: "CLIENT" },
        { placeholder: "[[IP_01]]", original: "10.20.30.40", category: "IP" },
      ],
      total_hits: 2,
    };
    const previewSpy = vi
      .spyOn(apiClient, "previewDesensitization")
      .mockResolvedValue(previewData);

    const streamSpy = vi
      .spyOn(apiClient, "streamReview")
      .mockImplementation(async (_sid, _payload, handlers) => {
        handlers.onProgress?.({ type: "progress", stage: "llm_retry", percent: 100 });
        handlers.onDone?.({
          type: "done",
          session_id: "sess_1",
          status: "reviewed",
          cancelled: false,
          total_issues: 1,
          failed_chunks: [],
        });
      });

    render(
      <WorkbenchPage
        runtimeStatus={STANDARD_STATUS}
        activeSessionId="sess_1"
        onSessionChange={vi.fn()}
      />
    );

    await screen.findByText("1.1");

    // Desensitize preview modal
    await user.click(screen.getByRole("button", { name: /脱敏预览/ }));
    await waitFor(() => {
      expect(previewSpy).toHaveBeenCalledWith("sess_1");
    });
    const dialog = await screen.findByRole("dialog", { name: "脱敏预览" });
    const placeholderMatches = await within(dialog).findAllByText(/\[\[CLIENT_01\]\]/);
    expect(placeholderMatches.length).toBeGreaterThanOrEqual(2);
    await user.click(within(dialog).getByRole("button", { name: "关闭" }));

    // Failed chunks retry button
    const retryBtn = screen.getByRole("button", { name: /重试失败分块/ });
    await user.click(retryBtn);
    await waitFor(() => {
      expect(streamSpy).toHaveBeenCalledWith(
        "sess_1",
        expect.objectContaining({
          mode: "hybrid",
          retry_chunk_indices: [2],
        }),
        expect.any(Object),
        expect.any(AbortSignal)
      );
    });

    // Export dropdown disables .docx modes on txt session
    await user.click(screen.getByRole("button", { name: /导出/ }));
    const docxBtn = await screen.findByRole("button", { name: /修改版 \.docx/ });
    expect(docxBtn).toBeDisabled();
    const txtBtn = screen.getByRole("button", { name: /修改版文本/ });
    expect(txtBtn).toBeEnabled();
  });

  it("supports inline manual edit with protected-span warning, batch accept, and PDF page headers", async () => {
    const user = userEvent.setup();
    Element.prototype.scrollIntoView = vi.fn();

    const pdfAndFieldSession = buildSessionDetail({
      filename: "spec.pdf",
      file_format: "pdf",
      blocks: [
        {
          block_id: "p_edit",
          block_type: "paragraph",
          order_index: 0,
          heading_level: null,
          auto_number_prefix: null,
          original_text: "见图 1-1 核心组健。",
          text: "见图 1-1 核心组健。",
          editable: true,
          protected_spans: [{ start: 1, end: 5, kind: "field" }],
          source_meta: {},
          page_number: null,
        },
        {
          block_id: "pdf_1",
          block_type: "pdf_page_block",
          order_index: 1,
          heading_level: null,
          auto_number_prefix: null,
          original_text: "PDF 第一页只读内容。",
          text: "PDF 第一页只读内容。",
          editable: false,
          protected_spans: [],
          source_meta: {},
          page_number: 1,
        },
      ],
      issues: [
        {
          ...buildSessionDetail().issues[0],
          block_id: "p_edit",
          start_offset: 8,
          end_offset: 10,
        },
      ],
    });

    vi.spyOn(apiClient, "getSession").mockResolvedValue(pdfAndFieldSession);
    vi.spyOn(apiClient, "editBlock").mockRejectedValue(
      new ApiError(409, "修改区间触及 Word 域保护区，禁止直接改写")
    );
    const batchSpy = vi.spyOn(apiClient, "batchAccept").mockResolvedValue({
      session_id: "sess_1",
      accepted_count: 1,
      accepted_issue_ids: ["iss_1"],
      skipped_issue_ids: [],
      edit_cursor: 1,
      can_undo: true,
      can_redo: false,
    });

    render(
      <WorkbenchPage
        runtimeStatus={STANDARD_STATUS}
        activeSessionId="sess_1"
        onSessionChange={vi.fn()}
      />
    );

    // PDF page header renders
    expect(await screen.findByText("第 1 页 · 只读")).toBeInTheDocument();

    // Double-click block with protected_spans -> shows field protection hint & surfaces 409 error
    const editBlockEl = screen.getByTestId("doc-block-p_edit");
    await user.dblClick(editBlockEl);
    expect(await within(editBlockEl).findByText(/Word 域代码保护区/)).toBeInTheDocument();
    const textarea = within(editBlockEl).getByLabelText("编辑段落正文");
    await user.clear(textarea);
    await user.type(textarea, "改动域内容");
    await user.click(within(editBlockEl).getByRole("button", { name: /保存修改/ }));
    expect(
      await within(editBlockEl).findByText(/修改区间触及 Word 域保护区/)
    ).toBeInTheDocument();

    // Batch accept button triggers batchAccept API
    const batchBtn = screen.getByRole("button", { name: /一键采纳高置信规则项/ });
    await user.click(batchBtn);
    await waitFor(() => {
      expect(batchSpy).toHaveBeenCalledWith("sess_1", { min_confidence: 0.85 });
    });
  });

  it("aborts active SSE stream, resets session-scoped UI state, and blocks stale updates on session switch or clear to null", async () => {
    const user = userEvent.setup();
    Element.prototype.scrollIntoView = vi.fn();

    function createDeferred<T>() {
      let resolve!: (value: T | PromiseLike<T>) => void;
      let reject!: (reason?: unknown) => void;
      const promise = new Promise<T>((res, rej) => {
        resolve = res;
        reject = rej;
      });
      return { promise, resolve, reject };
    }

    const sessionA = buildSessionDetail({
      id: "sess_a",
      title: "会话A报告",
      filename: "a.docx",
    });
    const sessionB = buildSessionDetail({
      id: "sess_b",
      title: "会话B报告",
      filename: "b.docx",
      blocks: [
        {
          block_id: "b0",
          block_type: "paragraph",
          order_index: 0,
          heading_level: null,
          auto_number_prefix: null,
          original_text: "会话B专属正文。",
          text: "会话B专属正文。",
          editable: true,
          protected_spans: [],
          source_meta: {},
          page_number: null,
        },
      ],
      issues: [],
    });
    const sessionC = buildSessionDetail({
      id: "sess_c",
      title: "会话C报告",
      filename: "c.docx",
    });

    const sessionCDeferred = createDeferred<SessionDetail>();
    vi.spyOn(apiClient, "getSession").mockImplementation((sid) => {
      if (sid === "sess_a") return Promise.resolve(sessionA);
      if (sid === "sess_b") return Promise.resolve(sessionB);
      return sessionCDeferred.promise;
    });

    vi.spyOn(apiClient, "previewDesensitization").mockResolvedValue({
      session_id: "sess_a",
      items: [],
      mappings: [],
      total_hits: 0,
    });

    const signalHolder: { current: AbortSignal | null } = { current: null };
    const streamADeferred = createDeferred<void>();
    vi.spyOn(apiClient, "streamReview").mockImplementation(
      (_sid, _payload, handlers, signal) => {
        signalHolder.current = signal;
        handlers.onProgress?.({
          type: "progress",
          stage: "lexicon",
          percent: 45,
          message: "扫描会话A中...",
        });
        return streamADeferred.promise;
      }
    );

    const { rerender } = render(
      <WorkbenchPage
        runtimeStatus={STANDARD_STATUS}
        activeSessionId="sess_a"
        onSessionChange={vi.fn()}
      />
    );

    expect(await screen.findByText("会话A报告")).toBeInTheDocument();

    // Open desensitize preview modal & start SSE review on session A
    await user.click(screen.getByRole("button", { name: /脱敏预览/ }));
    expect(await screen.findByRole("dialog", { name: "脱敏预览" })).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "关闭" }));

    await user.click(screen.getByRole("button", { name: /开始检验/ }));
    expect(await screen.findByTestId("review-progress-bar")).toHaveAttribute(
      "data-status",
      "running"
    );

    // Re-open desensitize preview modal right before switching sessions
    await user.click(screen.getByRole("button", { name: /脱敏预览/ }));
    expect(await screen.findByRole("dialog", { name: "脱敏预览" })).toBeInTheDocument();

    // Switch to session B mid-stream
    rerender(
      <WorkbenchPage
        runtimeStatus={STANDARD_STATUS}
        activeSessionId="sess_b"
        onSessionChange={vi.fn()}
      />
    );

    // Old stream signal was aborted and session-scoped UI state was reset
    expect(signalHolder.current).not.toBeNull();
    expect(signalHolder.current?.aborted).toBe(true);
    expect(screen.queryByRole("dialog", { name: "脱敏预览" })).not.toBeInTheDocument();
    expect(screen.queryByTestId("review-progress-bar")).not.toBeInTheDocument();
    expect(await screen.findByText("会话B报告")).toBeInTheDocument();
    expect(await screen.findByTestId("mock-docx-original-pane")).toHaveAttribute(
      "data-session-id",
      "sess_b"
    );
    await user.click(screen.getByRole("button", { name: "精简审校" }));
    expect(await screen.findByText("会话B专属正文。")).toBeInTheDocument();

    // Resolving stale session A stream must NOT overwrite session B
    await act(async () => {
      streamADeferred.resolve();
    });
    await waitFor(() => {
      expect(screen.getByText("会话B专属正文。")).toBeInTheDocument();
    });
    expect(screen.queryByText("会话A报告")).not.toBeInTheDocument();

    // Switch to session C (slow load), then immediately clear to null
    rerender(
      <WorkbenchPage
        runtimeStatus={STANDARD_STATUS}
        activeSessionId="sess_c"
        onSessionChange={vi.fn()}
      />
    );
    rerender(
      <WorkbenchPage
        runtimeStatus={STANDARD_STATUS}
        activeSessionId={null}
        onSessionChange={vi.fn()}
      />
    );

    expect(await screen.findByText("上传技术报告开始审校")).toBeInTheDocument();

    // Resolving stale getSession("sess_c") must NOT repopulate cleared workbench
    await act(async () => {
      sessionCDeferred.resolve(sessionC);
    });
    await waitFor(() => {
      expect(screen.getByText("上传技术报告开始审校")).toBeInTheDocument();
    });
    expect(screen.queryByText("会话C报告")).not.toBeInTheDocument();
  });

  it("renders failed and cancelled review progress bars with explicit non-green status colors", async () => {
    const user = userEvent.setup();
    Element.prototype.scrollIntoView = vi.fn();

    vi.spyOn(apiClient, "getSession").mockResolvedValue(buildSessionDetail());
    vi.spyOn(apiClient, "cancelReview").mockResolvedValue({
      session_id: "sess_1",
      cancelled: true,
    });

    // 1. Pre-flight HTTP 403 error
    const streamSpy = vi
      .spyOn(apiClient, "streamReview")
      .mockRejectedValueOnce(new ApiError(403, "内网策略阻止外发请求"));

    render(
      <WorkbenchPage
        runtimeStatus={STANDARD_STATUS}
        activeSessionId="sess_1"
        onSessionChange={vi.fn()}
      />
    );

    await screen.findByText("技术方案报告");
    await user.click(screen.getByRole("button", { name: /开始检验/ }));

    const errorBar = await screen.findByTestId("review-progress-bar");
    await waitFor(() => {
      expect(errorBar).toHaveAttribute("data-status", "error");
    });
    expect(errorBar).toHaveClass("bg-rose-500");
    expect(errorBar).not.toHaveClass("bg-emerald-500");
    expect(screen.getByRole("alert")).toHaveTextContent("内网策略阻止外发请求");

    // 2. SSE in-stream error event
    streamSpy.mockImplementationOnce(async (_sid, _payload, handlers) => {
      handlers.onProgress?.({ type: "progress", stage: "llm", percent: 30 });
      handlers.onError?.({ type: "error", detail: "模型响应解析异常" });
    });

    await user.click(screen.getByRole("button", { name: /开始检验/ }));
    const sseErrorBar = await screen.findByTestId("review-progress-bar");
    await waitFor(() => {
      expect(sseErrorBar).toHaveAttribute("data-status", "error");
    });
    expect(sseErrorBar).toHaveClass("bg-rose-500");
    expect(sseErrorBar).not.toHaveClass("bg-emerald-500");

    // 3. Cancelled review via Stop button (AbortError)
    streamSpy.mockImplementationOnce((_sid, _payload, handlers, signal) => {
      handlers.onProgress?.({ type: "progress", stage: "llm", percent: 55 });
      return new Promise<void>((_resolve, reject) => {
        signal.addEventListener("abort", () => {
          const err = new Error("Aborted");
          err.name = "AbortError";
          reject(err);
        });
      });
    });

    await user.click(screen.getByRole("button", { name: /开始检验/ }));
    const stopBtn = await screen.findByRole("button", { name: /停止检验/ });
    await user.click(stopBtn);

    const cancelledBar = await screen.findByTestId("review-progress-bar");
    await waitFor(() => {
      expect(cancelledBar).toHaveAttribute("data-status", "cancelled");
    });
    expect(cancelledBar).toHaveClass("bg-amber-500");
    expect(cancelledBar).not.toHaveClass("bg-emerald-500");
  });

  it("keeps quick-action popover open while action is pending and on error, closing only on success", async () => {
    const user = userEvent.setup();
    Element.prototype.scrollIntoView = vi.fn();

    const initialSession = buildSessionDetail();
    vi.spyOn(apiClient, "getSession").mockResolvedValue(initialSession);

    let rejectFirstAccept!: (err: Error) => void;
    const firstAcceptPromise = new Promise<never>((_resolve, reject) => {
      rejectFirstAccept = reject;
    });
    const acceptSpy = vi
      .spyOn(apiClient, "acceptIssue")
      .mockReturnValueOnce(firstAcceptPromise)
      .mockResolvedValueOnce({
        session_id: "sess_1",
        issue: { ...initialSession.issues[0], status: "accepted" },
        block: { ...initialSession.blocks[1], text: "核心组件达到500Mpa。" },
        block_issues: [{ ...initialSession.issues[0], status: "accepted" }],
        edit_op: {
          op_id: "op_1",
          session_id: "sess_1",
          block_id: "b1",
          before_text: "核心组健达到500Mpa。",
          after_text: "核心组件达到500Mpa。",
          edit_start: 2,
          edit_end: 4,
          new_text: "组件",
          before_protected_spans: [],
          after_protected_spans: [],
          issue_snapshots_before: [],
          issue_snapshots_after: [],
          trigger_issue_id: "iss_1",
          created_at: "2026-12-17T00:01:00Z",
        },
        edit_cursor: 1,
        can_undo: true,
        can_redo: false,
        feedback: null,
      });

    render(
      <WorkbenchPage
        runtimeStatus={STANDARD_STATUS}
        activeSessionId="sess_1"
        onSessionChange={vi.fn()}
      />
    );

    await screen.findByTestId("mock-docx-original-pane");
    await user.click(screen.getByRole("button", { name: "精简审校" }));

    const highlightSpan = await screen.findByTestId("highlight-span-b1-iss_1");
    await user.click(highlightSpan);
    const popover = await screen.findByTestId("quick-action-popover");

    // Click accept while deferred Promise is pending -> popover stays open and buttons are disabled
    const popoverAcceptBtn = within(popover).getByRole("button", { name: /替换\/采纳/ });
    const popoverIgnoreBtn = within(popover).getByRole("button", { name: /忽略/ });
    await user.click(popoverAcceptBtn);

    expect(screen.getByTestId("quick-action-popover")).toBeInTheDocument();
    expect(popoverAcceptBtn).toBeDisabled();
    expect(popoverIgnoreBtn).toBeDisabled();

    // Reject with HTTP 409 -> error banner renders and popover stays open
    await act(async () => {
      rejectFirstAccept(new ApiError(409, "触及 Word 域保护区，无法替换"));
    });
    expect(await screen.findByRole("alert")).toHaveTextContent(
      "触及 Word 域保护区，无法替换"
    );
    expect(screen.getByTestId("quick-action-popover")).toBeInTheDocument();
    expect(popoverAcceptBtn).toBeEnabled();

    // Second click succeeds -> popover closes cleanly
    await user.click(popoverAcceptBtn);
    await waitFor(() => {
      expect(acceptSpy).toHaveBeenCalledTimes(2);
      expect(screen.queryByTestId("quick-action-popover")).not.toBeInTheDocument();
    });
  });

  it("disables document editing, block recheck, popover actions, and issue mutations while streaming review is active", async () => {
    const user = userEvent.setup();
    Element.prototype.scrollIntoView = vi.fn();

    const sessionWithSuperseded = buildSessionDetail({
      issues: [
        ...buildSessionDetail().issues,
        {
          issue_id: "iss_sup",
          session_id: "sess_1",
          block_id: "b1",
          start_offset: 6,
          end_offset: 9,
          orig_start_offset: 6,
          orig_end_offset: 9,
          original_text: "Mpa",
          suggested_text: "MPa",
          category: "unit_casing",
          severity: "warning",
          source: "hard_rule",
          reason: "单位大小写应为 MPa",
          status: "superseded",
          is_paragraph_level: false,
          confidence: 0.95,
          rule_code: "unit_casing",
        },
      ],
    });

    vi.spyOn(apiClient, "getSession").mockResolvedValue(sessionWithSuperseded);

    const streamControl: { finish: () => void } = { finish: () => {} };
    vi.spyOn(apiClient, "streamReview").mockImplementation((_sid, _payload, handlers) => {
      handlers.onProgress?.({ type: "progress", stage: "llm", percent: 40 });
      return new Promise<void>((resolve) => {
        streamControl.finish = () => {
          handlers.onDone?.({
            type: "done",
            session_id: "sess_1",
            status: "reviewed",
            cancelled: false,
            total_issues: 2,
            failed_chunks: [],
          });
          resolve();
        };
      });
    });

    render(
      <WorkbenchPage
        runtimeStatus={STANDARD_STATUS}
        activeSessionId="sess_1"
        onSessionChange={vi.fn()}
      />
    );

    await screen.findByTestId("mock-docx-original-pane");
    await user.click(screen.getByRole("button", { name: "精简审校" }));

    // Open quick-action popover before starting review
    const span = await screen.findByTestId("highlight-span-b1-iss_1");
    await user.click(span);
    const popover = await screen.findByTestId("quick-action-popover");

    // Start streaming review
    await user.click(screen.getByRole("button", { name: /开始检验/ }));
    expect(await screen.findByRole("button", { name: /停止检验/ })).toBeInTheDocument();

    // All mutation controls in DocumentPane & IssueListPane are disabled during active review
    expect(screen.getByRole("button", { name: /一键采纳高置信规则项/ })).toBeDisabled();
    expect(screen.getByRole("button", { name: /重新检验该段/ })).toBeDisabled();

    const issueCard = screen.getByTestId("issue-card-iss_1");
    expect(within(issueCard).getByRole("button", { name: /替换\/采纳/ })).toBeDisabled();
    expect(within(issueCard).getByRole("button", { name: /忽略/ })).toBeDisabled();
    expect(within(issueCard).getByRole("button", { name: /加入白名单/ })).toBeDisabled();
    expect(within(issueCard).getByRole("checkbox")).toBeDisabled();

    expect(within(popover).getByRole("button", { name: /替换\/采纳/ })).toBeDisabled();
    expect(within(popover).getByRole("button", { name: /忽略/ })).toBeDisabled();
    expect(within(popover).getByRole("button", { name: /加入白名单/ })).toBeDisabled();

    // Double-clicking an editable block does NOT enter inline edit mode during active review
    const editableBlock = screen.getByTestId("doc-block-b1");
    await user.dblClick(editableBlock);
    expect(screen.queryByLabelText("编辑段落正文")).not.toBeInTheDocument();

    // Finish streaming -> controls re-enable
    await act(async () => {
      streamControl.finish();
    });
    await waitFor(() => {
      expect(screen.getByRole("button", { name: /开始检验/ })).toBeInTheDocument();
      expect(within(issueCard).getByRole("button", { name: /替换\/采纳/ })).toBeEnabled();
      expect(screen.getByRole("button", { name: /重新检验该段/ })).toBeEnabled();
    });
  });

  it("renders Chinese category labels for Layer 2 hard rule slugs in issue cards and category filter", async () => {
    const user = userEvent.setup();
    Element.prototype.scrollIntoView = vi.fn();

    const sessionWithLayer2Issues = buildSessionDetail({
      blocks: [
        {
          block_id: "b0",
          block_type: "heading",
          order_index: 0,
          heading_level: 1,
          auto_number_prefix: "3",
          original_text: "测试结果",
          text: "测试结果",
          editable: true,
          protected_spans: [],
          source_meta: { para_idx: 0 },
          page_number: null,
        },
        {
          block_id: "b1",
          block_type: "paragraph",
          order_index: 1,
          heading_level: null,
          auto_number_prefix: null,
          original_text: "参见表9-9,压力500Mpa。",
          text: "参见表9-9,压力500Mpa。",
          editable: true,
          protected_spans: [],
          source_meta: { para_idx: 1 },
          page_number: null,
        },
      ],
      issues: [
        {
          issue_id: "iss_num",
          session_id: "sess_1",
          block_id: "b0",
          start_offset: 0,
          end_offset: 4,
          orig_start_offset: 0,
          orig_end_offset: 4,
          original_text: "测试结果",
          suggested_text: "",
          category: "numbering",
          severity: "warning",
          source: "hard_rule",
          reason: "章节标题跳号",
          status: "pending",
          is_paragraph_level: true,
          confidence: 0.92,
          rule_code: "heading_numbering",
        },
        {
          issue_id: "iss_ref",
          session_id: "sess_1",
          block_id: "b1",
          start_offset: 2,
          end_offset: 6,
          orig_start_offset: 2,
          orig_end_offset: 6,
          original_text: "表9-9",
          suggested_text: "",
          category: "cross_ref",
          severity: "warning",
          source: "hard_rule",
          reason: "未找到引用的表9-9",
          status: "pending",
          is_paragraph_level: false,
          confidence: 0.9,
          rule_code: "cross_ref",
        },
        {
          issue_id: "iss_unit",
          session_id: "sess_1",
          block_id: "b1",
          start_offset: 12,
          end_offset: 15,
          orig_start_offset: 12,
          orig_end_offset: 15,
          original_text: "Mpa",
          suggested_text: "MPa",
          category: "unit",
          severity: "warning",
          source: "hard_rule",
          reason: "单位大小写应为 MPa",
          status: "pending",
          is_paragraph_level: false,
          confidence: 0.96,
          rule_code: "unit_casing",
        },
        {
          issue_id: "iss_punct",
          session_id: "sess_1",
          block_id: "b1",
          start_offset: 6,
          end_offset: 7,
          orig_start_offset: 6,
          orig_end_offset: 7,
          original_text: ",",
          suggested_text: "，",
          category: "punctuation",
          severity: "info",
          source: "hard_rule",
          reason: "中文语境建议使用全角逗号",
          status: "pending",
          is_paragraph_level: false,
          confidence: 0.9,
          rule_code: "punctuation_width",
        },
      ],
    });

    vi.spyOn(apiClient, "getSession").mockResolvedValue(sessionWithLayer2Issues);

    render(
      <WorkbenchPage
        runtimeStatus={STANDARD_STATUS}
        activeSessionId="sess_1"
        onSessionChange={vi.fn()}
      />
    );

    const numCard = await screen.findByTestId("issue-card-iss_num");
    expect(within(numCard).getByText("编号规范")).toBeInTheDocument();
    expect(within(numCard).queryByText("numbering")).not.toBeInTheDocument();

    const refCard = screen.getByTestId("issue-card-iss_ref");
    expect(within(refCard).getByText("交叉引用")).toBeInTheDocument();
    expect(within(refCard).queryByText("cross_ref")).not.toBeInTheDocument();

    const unitCard = screen.getByTestId("issue-card-iss_unit");
    expect(within(unitCard).getByText("工程单位")).toBeInTheDocument();
    expect(within(unitCard).queryByText("unit")).not.toBeInTheDocument();

    const punctCard = screen.getByTestId("issue-card-iss_punct");
    expect(within(punctCard).getByText("标点格式")).toBeInTheDocument();
    expect(within(punctCard).queryByText("punctuation")).not.toBeInTheDocument();

    const categorySelect = screen.getByLabelText("按类别筛选");
    expect(within(categorySelect).getByRole("option", { name: "编号规范" })).toHaveValue("numbering");
    expect(within(categorySelect).getByRole("option", { name: "交叉引用" })).toHaveValue("cross_ref");
    expect(within(categorySelect).getByRole("option", { name: "工程单位" })).toHaveValue("unit");
    expect(within(categorySelect).getByRole("option", { name: "标点格式" })).toHaveValue("punctuation");

    await user.selectOptions(categorySelect, "unit");
    expect(screen.getByTestId("issue-card-iss_unit")).toBeInTheDocument();
    expect(screen.queryByTestId("issue-card-iss_num")).not.toBeInTheDocument();
  });

  it("highlights lowercase and non-ASCII desensitize placeholders in DesensitizePreviewModal", async () => {
    const user = userEvent.setup();
    Element.prototype.scrollIntoView = vi.fn();

    vi.spyOn(apiClient, "getSession").mockResolvedValue(buildSessionDetail());
    vi.spyOn(apiClient, "previewDesensitization").mockResolvedValue({
      session_id: "sess_1",
      items: [
        {
          block_id: "b1",
          original_text: "星辰科技与华能集团合作推进项目。",
          masked_text: "[[client_01]]与[[客户_01]]合作推进项目。",
          changed: true,
        },
      ],
      mappings: [
        { placeholder: "[[client_01]]", original: "星辰科技", category: "client" },
        { placeholder: "[[客户_01]]", original: "华能集团", category: "客户" },
      ],
      total_hits: 2,
    });

    render(
      <WorkbenchPage
        runtimeStatus={STANDARD_STATUS}
        activeSessionId="sess_1"
        onSessionChange={vi.fn()}
      />
    );

    await screen.findByText("技术方案报告");
    await user.click(screen.getByRole("button", { name: /脱敏预览/ }));

    const dialog = await screen.findByRole("dialog", { name: "脱敏预览" });
    const lowercaseBadges = within(dialog)
      .getAllByText("[[client_01]]")
      .filter((el) => el.tagName === "SPAN" && el.className.includes("bg-indigo-100"));
    const nonAsciiBadges = within(dialog)
      .getAllByText("[[客户_01]]")
      .filter((el) => el.tagName === "SPAN" && el.className.includes("bg-indigo-100"));

    expect(lowercaseBadges).toHaveLength(1);
    expect(nonAsciiBadges).toHaveLength(1);
  });

  it("accumulates polling issue_count in review progress when onIssues omits issues array", async () => {
    const user = userEvent.setup();
    Element.prototype.scrollIntoView = vi.fn();

    vi.spyOn(apiClient, "getSession").mockResolvedValue(buildSessionDetail());

    let finishReview!: () => void;
    vi.spyOn(apiClient, "streamReview").mockImplementation((_sid, _payload, handlers) => {
      handlers.onProgress?.({ type: "progress", stage: "lexicon", percent: 40 });
      handlers.onIssues?.({ type: "issues", stage: "lexicon", issue_count: 3 });
      handlers.onIssues?.({ type: "issues", stage: "hard_rule", issue_count: 2 });
      return new Promise<void>((resolve) => {
        finishReview = () => {
          handlers.onDone?.({
            type: "done",
            session_id: "sess_1",
            status: "reviewed",
            cancelled: false,
            total_issues: 5,
            failed_chunks: [],
          });
          resolve();
        };
      });
    });

    render(
      <WorkbenchPage
        runtimeStatus={STANDARD_STATUS}
        activeSessionId="sess_1"
        onSessionChange={vi.fn()}
      />
    );

    await screen.findByText("技术方案报告");
    await user.click(screen.getByRole("button", { name: /开始检验/ }));

    expect(await screen.findByText("实时检出 5 条候选问题...")).toBeInTheDocument();

    await act(async () => {
      finishReview();
    });
    expect(await screen.findByText("审校完成，共 5 条问题")).toBeInTheDocument();
  });

  it("defaults .docx to original view, switches to simplified view with images, click-to-zoom lightbox, VML/EMF placeholders, alignment, and fallback", async () => {
    const user = userEvent.setup();
    Element.prototype.scrollIntoView = vi.fn();

    const richDocxSession = buildSessionDetail({
      id: "sess_media",
      title: "含插图技术报告",
      filename: "含插图技术报告.docx",
      file_format: "docx",
      blocks: [
        {
          block_id: "b_img",
          block_type: "paragraph",
          order_index: 0,
          heading_level: null,
          auto_number_prefix: null,
          original_text: "",
          text: "",
          editable: false,
          protected_spans: [],
          source_meta: {
            para_idx: 0,
            alignment: "center",
            images: [
              {
                media_name: "arch diagram#1.png",
                rel_id: "rId4",
                content_type: "image/png",
                renderable: true,
                width_pt: 240,
                height_pt: 120,
                source_kind: "drawingml",
              },
            ],
          },
          page_number: null,
        },
        {
          block_id: "b_caption",
          block_type: "paragraph",
          order_index: 1,
          heading_level: null,
          auto_number_prefix: null,
          original_text: "图 1-1 系统总体架构图",
          text: "图 1-1 系统总体架构图",
          editable: true,
          protected_spans: [],
          source_meta: {
            para_idx: 1,
            alignment: "center",
            is_caption_style: true,
          },
          page_number: null,
        },
        {
          block_id: "b_emf",
          block_type: "paragraph",
          order_index: 2,
          heading_level: null,
          auto_number_prefix: null,
          original_text: "",
          text: "",
          editable: false,
          protected_spans: [],
          source_meta: {
            para_idx: 2,
            images: [
              {
                media_name: "formula1.emf",
                rel_id: "rId5",
                content_type: "image/x-emf",
                renderable: false,
                width_pt: 120,
                height_pt: 48,
                source_kind: "vml",
              },
            ],
          },
          page_number: null,
        },
        {
          block_id: "b_vml",
          block_type: "paragraph",
          order_index: 3,
          heading_level: null,
          auto_number_prefix: null,
          original_text: "",
          text: "",
          editable: false,
          protected_spans: [],
          source_meta: {
            para_idx: 3,
            has_drawing: true,
            drawing_text_preview: "主变电站 220kV 接线示意图",
          },
          page_number: null,
        },
        {
          block_id: "b_empty",
          block_type: "paragraph",
          order_index: 4,
          heading_level: null,
          auto_number_prefix: null,
          original_text: "",
          text: "",
          editable: true,
          protected_spans: [],
          source_meta: { para_idx: 4 },
          page_number: null,
        },
      ],
      issues: [],
    });

    vi.spyOn(apiClient, "getSession").mockResolvedValue(richDocxSession);

    render(
      <WorkbenchPage
        runtimeStatus={{ ...STANDARD_STATUS, libreoffice_available: false }}
        activeSessionId="sess_media"
        onSessionChange={vi.fn()}
      />
    );

    // 1. Defaults to 原版纸面
    const originalPane = await screen.findByTestId("mock-docx-original-pane");
    expect(originalPane).toHaveAttribute("data-session-id", "sess_media");
    expect(screen.getByRole("button", { name: "原版纸面" })).toHaveAttribute("aria-pressed", "true");
    expect(screen.getByRole("button", { name: "精简审校" })).toHaveAttribute(
      "aria-pressed",
      "false"
    );

    // 2. Switch to 精简审校
    await user.click(screen.getByRole("button", { name: "精简审校" }));
    expect(screen.queryByTestId("mock-docx-original-pane")).not.toBeInTheDocument();
    expect(screen.getByRole("button", { name: "精简审校" })).toHaveAttribute("aria-pressed", "true");

    // 3. Renderable image block shows <img> with encoded media URL and NO "空段落"
    const imgBlock = screen.getByTestId("doc-block-b_img");
    expect(within(imgBlock).queryByText(/空段落/)).not.toBeInTheDocument();
    const imgEl = within(imgBlock).getByRole("img", { name: /arch diagram#1\.png/ });
    expect(imgEl).toHaveAttribute(
      "src",
      "/api/v1/sessions/sess_media/media/arch%20diagram%231.png"
    );

    // Click image -> opens zoom lightbox modal, Escape closes it
    await user.click(within(imgBlock).getByRole("button", { name: /放大查看图片/ }));
    const lightbox = await screen.findByRole("dialog", { name: "图片大图预览" });
    expect(within(lightbox).getByRole("img")).toHaveAttribute(
      "src",
      "/api/v1/sessions/sess_media/media/arch%20diagram%231.png"
    );
    await user.keyboard("{Escape}");
    expect(screen.queryByRole("dialog", { name: "图片大图预览" })).not.toBeInTheDocument();

    // 4. Non-renderable EMF block renders placeholder card without <img> or "空段落"
    const emfBlock = screen.getByTestId("doc-block-b_emf");
    expect(within(emfBlock).queryByText(/空段落/)).not.toBeInTheDocument();
    expect(within(emfBlock).queryByRole("img")).not.toBeInTheDocument();
    expect(within(emfBlock).getByText(/formula1\.emf/)).toBeInTheDocument();
    expect(within(emfBlock).getByText(/EMF/)).toBeInTheDocument();

    // 5. VML/drawing block renders drawing placeholder card with drawing_text_preview and NO "空段落"
    const vmlBlock = screen.getByTestId("doc-block-b_vml");
    expect(within(vmlBlock).queryByText(/空段落/)).not.toBeInTheDocument();
    expect(within(vmlBlock).getByText(/主变电站 220kV 接线示意图/)).toBeInTheDocument();

    // 6. Alignment applied to caption block, while genuine empty block still displays 空段落
    const captionBlock = screen.getByTestId("doc-block-b_caption");
    expect(within(captionBlock).getByText("图 1-1 系统总体架构图").closest("div")).toHaveClass(
      "text-center"
    );
    expect(within(screen.getByTestId("doc-block-b_empty")).getByText(/空段落/)).toBeInTheDocument();

    // 7. Switching back to 原版纸面 and triggering render-failure fallback returns to 精简审校
    await user.click(screen.getByRole("button", { name: "原版纸面" }));
    expect(await screen.findByTestId("mock-docx-original-pane")).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "原版渲染失败降级" }));
    expect(screen.getByRole("button", { name: "精简审校" })).toHaveAttribute("aria-pressed", "true");
    expect(screen.getByTestId("doc-block-b_img")).toBeInTheDocument();
  });

  it("controls LibreOffice 1:1 PDF view visibility via runtimeStatus.libreoffice_available and falls back gracefully", async () => {
    const user = userEvent.setup();
    Element.prototype.scrollIntoView = vi.fn();

    vi.spyOn(apiClient, "getSession").mockResolvedValue(
      buildSessionDetail({ id: "sess_lo", edit_cursor: 3 })
    );

    const { rerender } = render(
      <WorkbenchPage
        runtimeStatus={{ ...STANDARD_STATUS, libreoffice_available: false }}
        activeSessionId="sess_lo"
        onSessionChange={vi.fn()}
      />
    );

    await screen.findByTestId("mock-docx-original-pane");
    // Hidden when libreoffice_available === false
    expect(screen.queryByRole("button", { name: /1:1 打印版/ })).not.toBeInTheDocument();

    // Shown when libreoffice_available === true
    rerender(
      <WorkbenchPage
        runtimeStatus={{
          ...STANDARD_STATUS,
          libreoffice_available: true,
          libreoffice_version: "LibreOffice 24.2",
        }}
        activeSessionId="sess_lo"
        onSessionChange={vi.fn()}
      />
    );

    const pdfBtn = screen.getByRole("button", { name: /1:1 打印版 \(PDF\)/ });
    expect(pdfBtn).toBeInTheDocument();
    await user.click(pdfBtn);

    const pdfPane = await screen.findByTestId("mock-pdf-preview-pane");
    expect(pdfPane).toHaveAttribute("data-session-id", "sess_lo");
    expect(pdfPane).toHaveAttribute("data-is-native-pdf", "false");
    expect(pdfPane).toHaveAttribute("data-edit-cursor", "3");

    // Fallback callback inside PdfPreviewPane switches to 精简审校
    await user.click(screen.getByRole("button", { name: "PDF渲染失败降级" }));
    expect(screen.getByRole("button", { name: "精简审校" })).toHaveAttribute("aria-pressed", "true");

    // Switch back to 1:1 PDF, then lose LibreOffice availability -> gracefully falls back out of PDF mode
    await user.click(screen.getByRole("button", { name: /1:1 打印版 \(PDF\)/ }));
    expect(await screen.findByTestId("mock-pdf-preview-pane")).toBeInTheDocument();

    rerender(
      <WorkbenchPage
        runtimeStatus={{ ...STANDARD_STATUS, libreoffice_available: false }}
        activeSessionId="sess_lo"
        onSessionChange={vi.fn()}
      />
    );
    expect(screen.queryByTestId("mock-pdf-preview-pane")).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /1:1 打印版/ })).not.toBeInTheDocument();
    expect(await screen.findByTestId("mock-docx-original-pane")).toBeInTheDocument();
  });

  it("allows .pdf toggle between simplified and native PDF without LibreOffice, restricts .txt to simplified, and resets view mode across session switches", async () => {
    const user = userEvent.setup();
    Element.prototype.scrollIntoView = vi.fn();

    const pdfSession = buildSessionDetail({
      id: "sess_pdf",
      title: "只读规范手册",
      filename: "只读规范手册.pdf",
      file_format: "pdf",
      blocks: [
        {
          block_id: "p1",
          block_type: "pdf_page_block",
          order_index: 0,
          heading_level: null,
          auto_number_prefix: null,
          original_text: "第二页关键指标组健。",
          text: "第二页关键指标组健。",
          editable: false,
          protected_spans: [],
          source_meta: {},
          page_number: 2,
        },
      ],
      issues: [
        {
          ...buildSessionDetail().issues[0],
          issue_id: "iss_pdf_1",
          session_id: "sess_pdf",
          block_id: "p1",
          start_offset: 7,
          end_offset: 9,
        },
      ],
    });

    const txtSession = buildSessionDetail({
      id: "sess_txt",
      title: "纯文本草稿",
      filename: "notes.txt",
      file_format: "txt",
      issues: [],
    });

    const docxSession = buildSessionDetail({
      id: "sess_docx_reset",
      title: "新报告文档",
      filename: "新报告文档.docx",
      file_format: "docx",
      issues: [],
    });

    vi.spyOn(apiClient, "getSession").mockImplementation(async (sid) => {
      if (sid === "sess_pdf") return pdfSession;
      if (sid === "sess_txt") return txtSession;
      return docxSession;
    });

    const { rerender } = render(
      <WorkbenchPage
        runtimeStatus={{ ...STANDARD_STATUS, libreoffice_available: false }}
        activeSessionId="sess_pdf"
        onSessionChange={vi.fn()}
      />
    );

    // 1. .pdf defaults to 精简审校 and exposes 原版 PDF even with libreoffice_available=false
    expect(await screen.findByText("第 2 页 · 只读")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "精简审校" })).toHaveAttribute("aria-pressed", "true");
    expect(screen.queryByRole("button", { name: "原版纸面" })).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /1:1 打印版/ })).not.toBeInTheDocument();

    // Selecting issue on page 2 then toggling to 原版 PDF passes isNativePdf=true & initialPage=2
    await user.click(screen.getByTestId("issue-card-iss_pdf_1"));
    await user.click(screen.getByRole("button", { name: "原版 PDF" }));
    const nativePdfPane = await screen.findByTestId("mock-pdf-preview-pane");
    expect(nativePdfPane).toHaveAttribute("data-session-id", "sess_pdf");
    expect(nativePdfPane).toHaveAttribute("data-is-native-pdf", "true");
    expect(nativePdfPane).toHaveAttribute("data-initial-page", "2");

    // 2. Switch to .txt -> resets cleanly to 精简审校 only (no original/PDF buttons)
    rerender(
      <WorkbenchPage
        runtimeStatus={{ ...STANDARD_STATUS, libreoffice_available: true }}
        activeSessionId="sess_txt"
        onSessionChange={vi.fn()}
      />
    );
    expect(await screen.findByText("纯文本草稿")).toBeInTheDocument();
    expect(screen.queryByTestId("mock-pdf-preview-pane")).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "原版纸面" })).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "原版 PDF" })).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /1:1 打印版/ })).not.toBeInTheDocument();
    expect(screen.getByText("系统总体架构")).toBeInTheDocument();

    // 3. Switch to .docx -> resets cleanly to 原版纸面
    rerender(
      <WorkbenchPage
        runtimeStatus={{ ...STANDARD_STATUS, libreoffice_available: false }}
        activeSessionId="sess_docx_reset"
        onSessionChange={vi.fn()}
      />
    );
    const resetDocxPane = await screen.findByTestId("mock-docx-original-pane");
    expect(resetDocxPane).toHaveAttribute("data-session-id", "sess_docx_reset");
  });

  it("builds properly encoded preview and media URLs via client helpers", () => {
    expect(getPreviewDocxUrl("sess/1?a=b")).toBe("/api/v1/sessions/sess%2F1%3Fa%3Db/preview.docx");
    expect(getPreviewPdfUrl("sess 2")).toBe("/api/v1/sessions/sess%202/preview.pdf");
    expect(getMediaUrl("sess_1", "图 1#a.png")).toBe(
      "/api/v1/sessions/sess_1/media/%E5%9B%BE%201%23a.png"
    );
    expect(apiClient.getPreviewDocxUrl("s1")).toBe("/api/v1/sessions/s1/preview.docx");
    expect(apiClient.getPreviewPdfUrl("s1")).toBe("/api/v1/sessions/s1/preview.pdf");
    expect(apiClient.getMediaUrl("s1", "img1.png")).toBe("/api/v1/sessions/s1/media/img1.png");
  });
});

describe("apiClient.streamReview SSE parser", () => {
  afterEach(() => {
    __resetSseFallbackForTests();
    vi.unstubAllGlobals();
  });

  it("parses chunked SSE frames across boundaries and propagates HTTP error details", async () => {
    const encoder = new TextEncoder();
    const sseChunks = [
      'event: progress\ndata: {"type":"progress","stage":"lexicon","percent":50,"message":"扫描中"}\n\n',
      'event: issues\ndata: {"type":"issues","stage":"lexicon","issues":[{"block_id":"b1","start_offset":0,"end_offset":2,"original_text":"组健","suggested_text":"组件","category":"typo","severity":"error","source":"lexicon","reason":"错字","is_paragraph_level":false,"confidence":0.95,"rule_code":"r1"}]}\n',
      '\nevent: done\ndata: {"type":"done","session_id":"sess_1","status":"reviewed","cancelled":false,"total_issues":1,"failed_chunks":[]}\n\n',
    ];

    const stream = new ReadableStream<Uint8Array>({
      start(controller) {
        for (const chunk of sseChunks) {
          controller.enqueue(encoder.encode(chunk));
        }
        controller.close();
      },
    });

    vi.stubGlobal(
      "fetch",
      vi.fn().mockResolvedValue(
        new Response(stream, {
          status: 200,
          headers: { "Content-Type": "text/event-stream" },
        })
      )
    );

    const progressEvents: number[] = [];
    const issueCounts: number[] = [];
    let doneStatus = "";

    const controller = new AbortController();
    await apiClient.streamReview(
      "sess_1",
      { mode: "offline", profile_id: "default" },
      {
        onProgress: (ev) => progressEvents.push(ev.percent),
        onIssues: (ev) => issueCounts.push(ev.issues?.length ?? 0),
        onDone: (ev) => {
          doneStatus = ev.status;
        },
      },
      controller.signal
    );

    expect(progressEvents).toEqual([50]);
    expect(issueCounts).toEqual([1]);
    expect(doneStatus).toBe("reviewed");

    // Pre-flight 403 error surfaces ApiError with detail
    vi.stubGlobal(
      "fetch",
      vi.fn().mockResolvedValue(
        new Response(JSON.stringify({ detail: "当前处于纯离线锁定模式" }), {
          status: 403,
          headers: {
            "Content-Type": "application/json",
            "X-WordCheck-API": "1",
          },
        })
      )
    );

    await expect(
      apiClient.streamReview(
        "sess_1",
        { mode: "hybrid" },
        {},
        new AbortController().signal
      )
    ).rejects.toMatchObject({
      status: 403,
      detail: "当前处于纯离线锁定模式",
    } satisfies Partial<ApiError>);
  });
});
