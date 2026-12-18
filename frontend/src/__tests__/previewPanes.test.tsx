import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { DocumentBlock, ReviewIssue } from "../api/types";

const { renderAsyncMock, getDocumentMock, pdfWorkerSrcHolder } = vi.hoisted(() => ({
  renderAsyncMock: vi.fn(),
  getDocumentMock: vi.fn(),
  pdfWorkerSrcHolder: { workerSrc: "" },
}));

vi.mock("docx-preview", () => ({
  renderAsync: (...args: unknown[]) => renderAsyncMock(...args),
}));

vi.mock("pdfjs-dist", () => ({
  GlobalWorkerOptions: pdfWorkerSrcHolder,
  getDocument: (...args: unknown[]) => getDocumentMock(...args),
}));

import { DocxOriginalPane } from "../components/DocxOriginalPane";
import { PdfPreviewPane } from "../components/PdfPreviewPane";
import { scrollElementCenteredInContainer } from "../utils/scrollHelper";

function makeDomRect(rect: { top: number; left: number; width: number; height: number }): DOMRect {
  return {
    x: rect.left,
    y: rect.top,
    top: rect.top,
    left: rect.left,
    width: rect.width,
    height: rect.height,
    right: rect.left + rect.width,
    bottom: rect.top + rect.height,
    toJSON: () => rect,
  } as DOMRect;
}

function makeBlock(overrides: Partial<DocumentBlock> & { block_id: string }): DocumentBlock {
  return {
    block_type: "paragraph",
    order_index: 0,
    heading_level: null,
    auto_number_prefix: null,
    original_text: overrides.text ?? "",
    text: "",
    editable: true,
    protected_spans: [],
    source_meta: {},
    page_number: null,
    ...overrides,
  };
}

function makeIssue(overrides: Partial<ReviewIssue>): ReviewIssue {
  return {
    issue_id: "iss_1",
    session_id: "sess_1",
    block_id: "b0",
    start_offset: 2,
    end_offset: 4,
    orig_start_offset: 2,
    orig_end_offset: 4,
    original_text: "组健",
    suggested_text: "组件",
    category: "typo",
    severity: "error",
    source: "lexicon",
    reason: "错别字：应为组件",
    status: "pending",
    is_paragraph_level: false,
    confidence: 0.95,
    rule_code: "lexicon_typo",
    ...overrides,
  };
}

function makeBinaryResponse(status = 200, body: unknown = new Uint8Array([1, 2, 3])): Response {
  if (status >= 400) {
    return new Response(JSON.stringify(body), {
      status,
      headers: { "Content-Type": "application/json" },
    });
  }
  const bytes = body instanceof Uint8Array ? body : new Uint8Array([1, 2, 3]);
  return {
    ok: true,
    status,
    statusText: "OK",
    headers: new Headers({ "Content-Type": "application/octet-stream" }),
    arrayBuffer: async () => bytes.buffer.slice(bytes.byteOffset, bytes.byteOffset + bytes.byteLength),
  } as unknown as Response;
}

describe("DocxOriginalPane", () => {
  const originalFetch = globalThis.fetch;
  const originalRevoke = URL.revokeObjectURL;
  const originalScrollIntoView = Element.prototype.scrollIntoView;

  beforeEach(() => {
    renderAsyncMock.mockReset();
    URL.revokeObjectURL = vi.fn();
  });

  afterEach(() => {
    globalThis.fetch = originalFetch;
    URL.revokeObjectURL = originalRevoke;
    Element.prototype.scrollIntoView = originalScrollIntoView;
    vi.restoreAllMocks();
  });

  it("renders preview.docx, supports quick-action popover, inline edit, incremental DOM patch without re-running renderAsync, and revokes blob URLs on unmount", async () => {
    const fetchMock = vi.fn().mockResolvedValue(makeBinaryResponse(200));
    globalThis.fetch = fetchMock as unknown as typeof fetch;

    renderAsyncMock.mockImplementation(
      async (_buf: ArrayBuffer, bodyEl: HTMLElement, styleEl: HTMLElement) => {
        styleEl.textContent = "@font-face { src: url('blob:mock-font-1'); }";
        bodyEl.innerHTML = `
          <div class="docx-wrapper">
            <section class="docx">
              <article>
                <p><span style="font-weight:700">核心组</span><span style="color:rgb(15,23,42)">健设计方案。</span></p>
                <p><span>第二段保持不变。</span></p>
                <p><img src="blob:mock-img-1" alt="figure" /></p>
              </article>
            </section>
          </div>
        `;
      }
    );

    const blocks = [
      makeBlock({
        block_id: "b0",
        order_index: 0,
        text: "核心组健设计方案。",
        source_meta: { para_idx: 0 },
      }),
      makeBlock({
        block_id: "b1",
        order_index: 1,
        text: "第二段保持不变。",
        source_meta: { para_idx: 1 },
      }),
    ];
    const issues = [makeIssue({ issue_id: "iss_1", block_id: "b0", start_offset: 2, end_offset: 4 })];

    const onSelectIssue = vi.fn();
    const onAcceptIssue = vi.fn().mockResolvedValue(true);
    const onSaveBlockEdit = vi.fn().mockResolvedValue(null);

    const { container, rerender, unmount } = render(
      <DocxOriginalPane
        sessionId="sess_docx_1"
        blocks={blocks}
        issues={issues}
        selectedIssueId={null}
        onSelectIssue={onSelectIssue}
        onAcceptIssue={onAcceptIssue}
        onSaveBlockEdit={onSaveBlockEdit}
      />
    );

    await waitFor(() => {
      expect(renderAsyncMock).toHaveBeenCalledTimes(1);
    });

    // Verify exact renderAsync options required by spec
    expect(renderAsyncMock.mock.calls[0][3]).toEqual({
      inWrapper: true,
      breakPages: true,
      ignoreLastRenderedPageBreak: false,
      renderHeaders: true,
      renderFooters: true,
      useBase64URL: false,
    });
    expect(fetchMock).toHaveBeenCalledWith(
      "/api/v1/sessions/sess_docx_1/preview.docx",
      expect.objectContaining({ cache: "no-store" })
    );

    // Wait for highlights to be applied across runs
    const highlightSpans = await waitFor(() => {
      const spans = container.querySelectorAll<HTMLElement>('span[data-issue-id="iss_1"]');
      expect(spans).toHaveLength(2);
      return spans;
    });

    const p1Before = container.querySelector<HTMLElement>('[data-block-id="b1"]');
    expect(p1Before).not.toBeNull();

    // Click wavy underline -> opens quick-action popover & calls onSelectIssue
    fireEvent.click(highlightSpans[0]);
    expect(onSelectIssue).toHaveBeenCalledWith(issues[0]);
    expect(screen.getByTestId("docx-quick-action-popover")).toBeInTheDocument();

    // Click accept button in popover
    fireEvent.click(screen.getByRole("button", { name: /替换\/采纳/ }));
    await waitFor(() => {
      expect(onAcceptIssue).toHaveBeenCalledWith(issues[0]);
    });

    // Simulate parent updating block text & marking issue accepted -> incremental patch, NO second renderAsync!
    const updatedBlocks = [
      makeBlock({
        block_id: "b0",
        order_index: 0,
        text: "核心组件设计方案。",
        source_meta: { para_idx: 0 },
      }),
      blocks[1],
    ];
    const updatedIssues = [{ ...issues[0], status: "accepted" as const }];

    rerender(
      <DocxOriginalPane
        sessionId="sess_docx_1"
        blocks={updatedBlocks}
        issues={updatedIssues}
        selectedIssueId={null}
        onSelectIssue={onSelectIssue}
        onAcceptIssue={onAcceptIssue}
        onSaveBlockEdit={onSaveBlockEdit}
      />
    );

    await waitFor(() => {
      expect(container.querySelector('[data-block-id="b0"]')?.textContent).toBe(
        "核心组件设计方案。"
      );
    });
    expect(renderAsyncMock).toHaveBeenCalledTimes(1);
    expect(container.querySelectorAll('span[data-issue-id="iss_1"]')).toHaveLength(0);
    // Sibling paragraph DOM identity preserved
    expect(container.querySelector('[data-block-id="b1"]')).toBe(p1Before);

    // Double-click paragraph to open inline editor and save
    fireEvent.doubleClick(container.querySelector('[data-block-id="b0"]')!);
    const textarea = screen.getByLabelText("编辑段落正文");
    fireEvent.change(textarea, { target: { value: "核心组件优化设计方案。" } });
    fireEvent.click(screen.getByRole("button", { name: /保存修改/ }));
    await waitFor(() => {
      expect(onSaveBlockEdit).toHaveBeenCalledWith("b0", "核心组件优化设计方案。");
    });

    // Zoom toggle works
    const btn125 = screen.getByRole("button", { name: "125%" });
    fireEvent.click(btn125);
    expect(btn125).toHaveAttribute("aria-pressed", "true");

    // Unmount revokes tracked blob URLs
    unmount();
    expect(URL.revokeObjectURL).toHaveBeenCalledWith("blob:mock-img-1");
    expect(URL.revokeObjectURL).toHaveBeenCalledWith("blob:mock-font-1");
  });

  it("shows Chinese error banner and invokes onFallbackToSimplified when preview.docx fetch fails", async () => {
    globalThis.fetch = vi
      .fn()
      .mockResolvedValue(
        makeBinaryResponse(500, { detail: "预览文档生成失败，请稍后重试。" })
      ) as unknown as typeof fetch;

    const onFallback = vi.fn();
    render(
      <DocxOriginalPane
        sessionId="sess_err"
        blocks={[]}
        issues={[]}
        selectedIssueId={null}
        onSelectIssue={vi.fn()}
        onSaveBlockEdit={vi.fn().mockResolvedValue(null)}
        onFallbackToSimplified={onFallback}
      />
    );

    expect(await screen.findByText("原版纸面加载失败")).toBeInTheDocument();
    expect(screen.getByText("预览文档生成失败，请稍后重试。")).toBeInTheDocument();

    fireEvent.click(screen.getByRole("button", { name: "切换到精简审校" }));
    expect(onFallback).toHaveBeenCalledTimes(1);
  });

  it("isolates overlapping renderAsync on session switch so stale render never clobbers live DOM or revokes active blob URLs", async () => {
    globalThis.fetch = vi.fn().mockImplementation(async () => makeBinaryResponse(200)) as unknown as typeof fetch;

    let resolveStaleRender!: () => void;
    const staleRenderGate = new Promise<void>((resolve) => {
      resolveStaleRender = resolve;
    });

    let callIdx = 0;
    renderAsyncMock.mockImplementation(
      async (_buf: ArrayBuffer, bodyEl: HTMLElement, styleEl: HTMLElement) => {
        const currentCall = ++callIdx;
        if (currentCall === 1) {
          // Stale session render completes AFTER fresh session has already committed
          await staleRenderGate;
          styleEl.textContent = "@font-face { src: url('blob:stale-font'); } .stale {}";
          bodyEl.innerHTML = `
            <div class="docx-wrapper">
              <section class="docx">
                <article><p><span>陈旧会话内容</span><img src="blob:stale-img" /></p></article>
              </section>
            </div>
          `;
          return;
        }
        styleEl.textContent = "@font-face { src: url('blob:fresh-font'); } .fresh {}";
        bodyEl.innerHTML = `
          <div class="docx-wrapper">
            <section class="docx">
              <article><p><span>最新会话内容</span><img src="blob:fresh-img" /></p></article>
            </section>
          </div>
        `;
      }
    );

    const blocksA = [
      makeBlock({ block_id: "a0", order_index: 0, text: "陈旧会话内容", source_meta: { para_idx: 0 } }),
    ];
    const blocksB = [
      makeBlock({ block_id: "b0", order_index: 0, text: "最新会话内容", source_meta: { para_idx: 0 } }),
    ];

    const { container, rerender } = render(
      <DocxOriginalPane
        sessionId="sess_stale"
        blocks={blocksA}
        issues={[]}
        selectedIssueId={null}
        onSelectIssue={vi.fn()}
        onSaveBlockEdit={vi.fn().mockResolvedValue(null)}
      />
    );

    // Wait until stale session enters renderAsync
    await waitFor(() => {
      expect(renderAsyncMock).toHaveBeenCalledTimes(1);
    });

    // Switch to fresh session while stale renderAsync is still in flight
    rerender(
      <DocxOriginalPane
        sessionId="sess_fresh"
        blocks={blocksB}
        issues={[]}
        selectedIssueId={null}
        onSelectIssue={vi.fn()}
        onSaveBlockEdit={vi.fn().mockResolvedValue(null)}
      />
    );

    // Wait until fresh session commits to live DOM
    await waitFor(() => {
      expect(container.querySelector('[data-block-id="b0"]')?.textContent).toBe("最新会话内容");
    });

    // Now let the stale renderAsync finish late
    resolveStaleRender();
    await waitFor(() => {
      expect(URL.revokeObjectURL).toHaveBeenCalledWith("blob:stale-img");
      expect(URL.revokeObjectURL).toHaveBeenCalledWith("blob:stale-font");
    });

    // Fresh session DOM, styles, and blob URLs remain completely intact
    expect(container.querySelector('[data-block-id="b0"]')?.textContent).toBe("最新会话内容");
    expect(container.textContent).not.toContain("陈旧会话内容");
    expect(URL.revokeObjectURL).not.toHaveBeenCalledWith("blob:fresh-img");
    expect(URL.revokeObjectURL).not.toHaveBeenCalledWith("blob:fresh-font");
  });

  it("still scrolls and pulses on right-pane reselection after reopening popover on an already-selected issue", async () => {
    globalThis.fetch = vi.fn().mockResolvedValue(makeBinaryResponse(200)) as unknown as typeof fetch;

    renderAsyncMock.mockImplementation(async (_buf: ArrayBuffer, bodyEl: HTMLElement) => {
      bodyEl.innerHTML = `
        <div class="docx-wrapper">
          <section class="docx">
            <article>
              <p><span>第一段组健文本。</span></p>
              <p><span>第二段500Mpa指标。</span></p>
            </article>
          </section>
        </div>
      `;
    });

    const blocks = [
      makeBlock({ block_id: "b0", order_index: 0, text: "第一段组健文本。", source_meta: { para_idx: 0 } }),
      makeBlock({ block_id: "b1", order_index: 1, text: "第二段500Mpa指标。", source_meta: { para_idx: 1 } }),
    ];
    const issues = [
      makeIssue({
        issue_id: "iss_1",
        block_id: "b0",
        start_offset: 3,
        end_offset: 5,
        original_text: "组健",
      }),
      makeIssue({
        issue_id: "iss_2",
        block_id: "b1",
        start_offset: 6,
        end_offset: 9,
        original_text: "Mpa",
        suggested_text: "MPa",
        source: "hard_rule",
      }),
    ];

    const scrollIntoViewSpy = vi.fn();
    Element.prototype.scrollIntoView = scrollIntoViewSpy;
    const viewportScrollToSpy = vi.fn((opts?: ScrollToOptions | number, y?: number) => {
      if (typeof opts === "object" && opts !== null) {
        if (typeof opts.top === "number") viewport.scrollTop = opts.top;
        if (typeof opts.left === "number") viewport.scrollLeft = opts.left;
      } else if (typeof opts === "number" && typeof y === "number") {
        viewport.scrollLeft = opts;
        viewport.scrollTop = y;
      }
    });
    const onSelectIssue = vi.fn();

    const { container, rerender } = render(
      <DocxOriginalPane
        sessionId="sess_select"
        blocks={blocks}
        issues={issues}
        selectedIssueId="iss_1"
        onSelectIssue={onSelectIssue}
        onSaveBlockEdit={vi.fn().mockResolvedValue(null)}
      />
    );

    const viewport = container.querySelector<HTMLElement>(".workbench-scroll")!;
    expect(viewport).not.toBeNull();
    viewport.scrollTo = viewportScrollToSpy as unknown as HTMLElement["scrollTo"];

    const span1 = await waitFor(() => {
      const el = container.querySelector<HTMLElement>('span[data-issue-id="iss_1"]');
      expect(el).not.toBeNull();
      return el!;
    });

    await waitFor(() => {
      expect(viewportScrollToSpy).toHaveBeenCalled();
    });
    // Clear initial mount scroll count
    viewportScrollToSpy.mockClear();

    // Click already-selected iss_1 underline to reopen its popover (selectedIssueId stays "iss_1")
    fireEvent.click(span1);
    expect(screen.getByTestId("docx-quick-action-popover")).toBeInTheDocument();

    // Select iss_2 from right-hand issue list
    rerender(
      <DocxOriginalPane
        sessionId="sess_select"
        blocks={blocks}
        issues={issues}
        selectedIssueId="iss_2"
        onSelectIssue={onSelectIssue}
        onSaveBlockEdit={vi.fn().mockResolvedValue(null)}
      />
    );
    await waitFor(() => {
      expect(viewportScrollToSpy).toHaveBeenCalledTimes(1);
    });
    viewportScrollToSpy.mockClear();

    // Select iss_1 again from right-hand issue list -> MUST still scroll via viewport.scrollTo and pulse b0 after settling!
    rerender(
      <DocxOriginalPane
        sessionId="sess_select"
        blocks={blocks}
        issues={issues}
        selectedIssueId="iss_1"
        onSelectIssue={onSelectIssue}
        onSaveBlockEdit={vi.fn().mockResolvedValue(null)}
      />
    );

    await waitFor(() => {
      expect(viewportScrollToSpy).toHaveBeenCalledTimes(1);
    });
    await waitFor(() => {
      expect(container.querySelector('[data-block-id="b0"]')?.classList.contains("block-pulse")).toBe(
        true
      );
    });
    expect(scrollIntoViewSpy).not.toHaveBeenCalled();
  });

  it("prevents default navigation when clicking a wavy highlight inside a Word hyperlink <a>", async () => {
    globalThis.fetch = vi.fn().mockResolvedValue(makeBinaryResponse(200)) as unknown as typeof fetch;

    renderAsyncMock.mockImplementation(async (_buf: ArrayBuffer, bodyEl: HTMLElement) => {
      bodyEl.innerHTML = `
        <div class="docx-wrapper">
          <section class="docx">
            <article>
              <p><a href="https://example.com"><span>参考组健规范</span></a></p>
            </article>
          </section>
        </div>
      `;
    });

    const blocks = [
      makeBlock({ block_id: "b0", order_index: 0, text: "参考组健规范", source_meta: { para_idx: 0 } }),
    ];
    const issues = [
      makeIssue({
        issue_id: "iss_link",
        block_id: "b0",
        start_offset: 2,
        end_offset: 4,
        original_text: "组健",
      }),
    ];

    const { container } = render(
      <DocxOriginalPane
        sessionId="sess_link"
        blocks={blocks}
        issues={issues}
        selectedIssueId={null}
        onSelectIssue={vi.fn()}
        onSaveBlockEdit={vi.fn().mockResolvedValue(null)}
      />
    );

    const spanInLink = await waitFor(() => {
      const el = container.querySelector<HTMLElement>('a span[data-issue-id="iss_link"]');
      expect(el).not.toBeNull();
      return el!;
    });

    const clickEvent = new MouseEvent("click", { bubbles: true, cancelable: true });
    fireEvent(spanInLink, clickEvent);

    expect(clickEvent.defaultPrevented).toBe(true);
    expect(await screen.findByTestId("docx-quick-action-popover")).toBeInTheDocument();
  });

  it("reconciles block edits made while preview.docx renderAsync is in flight instead of leaving stale DOM", async () => {
    globalThis.fetch = vi.fn().mockResolvedValue(makeBinaryResponse(200)) as unknown as typeof fetch;

    let resolveRender!: () => void;
    let pendingBodyEl: HTMLElement | null = null;
    renderAsyncMock.mockImplementation((_buf: ArrayBuffer, bodyEl: HTMLElement) => {
      pendingBodyEl = bodyEl;
      return new Promise<void>((resolve) => {
        resolveRender = () => {
          bodyEl.innerHTML = `
            <div class="docx-wrapper">
              <section class="docx">
                <article>
                  <p><span>系统采用部暑方案进行上线。</span></p>
                </article>
              </section>
            </div>
          `;
          resolve();
        };
      });
    });

    const preEditBlock = makeBlock({
      block_id: "b0",
      order_index: 0,
      original_text: "系统采用部暑方案进行上线。",
      text: "系统采用部暑方案进行上线。",
      source_meta: { para_idx: 0 },
    });
    const pendingIssue = makeIssue({
      issue_id: "iss_race",
      block_id: "b0",
      start_offset: 4,
      end_offset: 6,
      original_text: "部暑",
      suggested_text: "部署",
      status: "pending",
    });

    const { container, rerender } = render(
      <DocxOriginalPane
        sessionId="sess_race"
        blocks={[preEditBlock]}
        issues={[pendingIssue]}
        selectedIssueId={null}
        onSelectIssue={vi.fn()}
        onSaveBlockEdit={vi.fn().mockResolvedValue(null)}
      />
    );

    // Wait until fetch finished and renderAsync is actively in flight with pre-edit DOM
    await waitFor(() => {
      expect(renderAsyncMock).toHaveBeenCalledTimes(1);
      expect(pendingBodyEl).not.toBeNull();
    });

    // User accepts the issue in IssueListPane WHILE renderAsync is still pending
    const postEditBlock = {
      ...preEditBlock,
      text: "系统采用部署方案进行上线。",
    };
    const acceptedIssue = {
      ...pendingIssue,
      status: "accepted" as const,
    };

    rerender(
      <DocxOriginalPane
        sessionId="sess_race"
        blocks={[postEditBlock]}
        issues={[acceptedIssue]}
        selectedIssueId={null}
        onSelectIssue={vi.fn()}
        onSaveBlockEdit={vi.fn().mockResolvedValue(null)}
      />
    );

    // Now resolve renderAsync (which injects the stale pre-edit DOM text "部暑")
    resolveRender();

    // Committed live DOM MUST immediately reflect post-edit text "部署" with zero stale highlights
    await waitFor(() => {
      const p0 = container.querySelector<HTMLElement>('[data-block-id="b0"]');
      expect(p0).not.toBeNull();
      expect(p0?.textContent).toBe("系统采用部署方案进行上线。");
    });
    expect(container.querySelectorAll('span[data-issue-highlight="true"]')).toHaveLength(0);
    expect(renderAsyncMock).toHaveBeenCalledTimes(1);

    // Subsequent undo AFTER ready must still patch DOM back to "部暑" and restore the highlight
    rerender(
      <DocxOriginalPane
        sessionId="sess_race"
        blocks={[preEditBlock]}
        issues={[pendingIssue]}
        selectedIssueId={null}
        onSelectIssue={vi.fn()}
        onSaveBlockEdit={vi.fn().mockResolvedValue(null)}
      />
    );

    await waitFor(() => {
      const p0 = container.querySelector<HTMLElement>('[data-block-id="b0"]');
      expect(p0?.textContent).toBe("系统采用部暑方案进行上线。");
      expect(container.querySelector('span[data-issue-id="iss_race"]')).not.toBeNull();
    });
    expect(renderAsyncMock).toHaveBeenCalledTimes(1);
  });

  it("test_docx_original_pane_scrolls_via_viewport_rect_and_uses_instant_for_long_jumps", async () => {
    globalThis.fetch = vi.fn().mockResolvedValue(makeBinaryResponse(200)) as unknown as typeof fetch;

    renderAsyncMock.mockImplementation(async (_buf: ArrayBuffer, bodyEl: HTMLElement) => {
      bodyEl.innerHTML = `
        <div class="docx-wrapper">
          <section class="docx">
            <article>
              <p><span>短距离测试段落组健内容。</span></p>
              <p><span>超长跨页目标段落部暑方案。</span></p>
            </article>
          </section>
        </div>
      `;
    });

    const blocks = [
      makeBlock({
        block_id: "b0",
        order_index: 0,
        text: "短距离测试段落组健内容。",
        source_meta: { para_idx: 0 },
      }),
      makeBlock({
        block_id: "b1",
        order_index: 1,
        text: "超长跨页目标段落部暑方案。",
        source_meta: { para_idx: 1 },
      }),
    ];
    const issues = [
      makeIssue({
        issue_id: "iss_near",
        block_id: "b0",
        start_offset: 7,
        end_offset: 9,
        original_text: "组健",
        suggested_text: "组件",
      }),
      makeIssue({
        issue_id: "iss_far",
        block_id: "b1",
        start_offset: 8,
        end_offset: 10,
        original_text: "部暑",
        suggested_text: "部署",
      }),
    ];

    // Controlled rAF queue for deterministic 2-frame verification
    let nextRafId = 1;
    const rafQueue = new Map<number, FrameRequestCallback>();
    vi.spyOn(window, "requestAnimationFrame").mockImplementation((cb: FrameRequestCallback) => {
      const id = nextRafId++;
      rafQueue.set(id, cb);
      return id;
    });
    const cancelRafSpy = vi
      .spyOn(window, "cancelAnimationFrame")
      .mockImplementation((id: number) => {
        rafQueue.delete(id);
      });
    const flushOneFrame = () => {
      const batch = Array.from(rafQueue.entries());
      rafQueue.clear();
      for (const [, cb] of batch) {
        cb(performance.now());
      }
    };

    const scrollIntoViewSpy = vi.fn();
    Element.prototype.scrollIntoView = scrollIntoViewSpy;
    const externalBlockRefs: { current: Record<string, HTMLElement | null> } = { current: {} };

    const { container, rerender, unmount } = render(
      <DocxOriginalPane
        sessionId="sess_long_doc"
        blocks={blocks}
        issues={issues}
        selectedIssueId={null}
        blockRefs={externalBlockRefs}
        onSelectIssue={vi.fn()}
        onSaveBlockEdit={vi.fn().mockResolvedValue(null)}
      />
    );

    await waitFor(() => {
      expect(container.querySelector('span[data-issue-id="iss_near"]')).not.toBeNull();
      expect(container.querySelector('span[data-issue-id="iss_far"]')).not.toBeNull();
    });
    const blockFar = container.querySelector<HTMLElement>('[data-block-id="b1"]')!;
    const blockNear = container.querySelector<HTMLElement>('[data-block-id="b0"]')!;

    // DocxOriginalPane owns its viewport-relative scroll and must not expose scaled nodes for parent scrollIntoView
    expect(externalBlockRefs.current["b0"]).toBeUndefined();
    expect(externalBlockRefs.current["b1"]).toBeUndefined();

    const viewport = container.querySelector<HTMLElement>('[data-testid="docx-original-viewport"]')!;
    expect(viewport).not.toBeNull();

    // Simulate 97002px long scaled (scale(1.064)) document viewport
    const scale = 1.064;
    const vpTop = 80;
    const vpHeight = 800;
    const scaledHeight = 24 * scale; // 25.536
    const scaledWidth = 64 * scale; // 68.096
    let simulatedScrollTop = 0;
    let simulatedScrollLeft = 0;
    let farDriftAfterFirstScroll = 0;
    let injectFarDriftOnNextScroll = true;

    Object.defineProperty(viewport, "scrollHeight", { configurable: true, value: 97002 });
    Object.defineProperty(viewport, "clientHeight", { configurable: true, value: vpHeight });
    Object.defineProperty(viewport, "scrollWidth", { configurable: true, value: 900 });
    Object.defineProperty(viewport, "clientWidth", { configurable: true, value: 900 });
    Object.defineProperty(viewport, "scrollTop", {
      configurable: true,
      get: () => simulatedScrollTop,
      set: (v: number) => {
        simulatedScrollTop = v;
      },
    });
    Object.defineProperty(viewport, "scrollLeft", {
      configurable: true,
      get: () => simulatedScrollLeft,
      set: (v: number) => {
        simulatedScrollLeft = v;
      },
    });

    const viewportScrollToSpy = vi.fn((opts?: ScrollToOptions | number, y?: number) => {
      if (typeof opts === "object" && opts !== null) {
        if (typeof opts.top === "number") simulatedScrollTop = opts.top;
        if (typeof opts.left === "number") simulatedScrollLeft = opts.left;
      } else if (typeof opts === "number" && typeof y === "number") {
        simulatedScrollLeft = opts;
        simulatedScrollTop = y;
      }
      // After the very first jump, inject a +180px layout drift (simulating late image/ResizeObserver shift)
      if (injectFarDriftOnNextScroll) {
        injectFarDriftOnNextScroll = false;
        farDriftAfterFirstScroll = 180;
      }
    });
    viewport.scrollTo = viewportScrollToSpy as unknown as HTMLElement["scrollTo"];

    // Target is +50000px below viewport top at scrollTop=0
    const farDocTop = vpTop + 50000;
    const expectedFirstTop = Math.round(50000 - (vpHeight - scaledHeight) / 2); // 49613
    const expectedCorrectedTop = expectedFirstTop + 180; // 49793
    const nearDeltaY = 300;
    const nearTargetTop = vpTop + (vpHeight - scaledHeight) / 2 + nearDeltaY;

    // Spy on prototype because applyBlockHighlights recreates active <span> nodes on selection change
    vi.spyOn(HTMLElement.prototype, "getBoundingClientRect").mockImplementation(function (
      this: HTMLElement
    ) {
      if (this === viewport) {
        return makeDomRect({ top: vpTop, left: 0, width: 900, height: vpHeight });
      }
      const issueId = this.getAttribute("data-issue-id");
      if (issueId === "iss_far") {
        return makeDomRect({
          top: farDocTop - simulatedScrollTop + farDriftAfterFirstScroll,
          left: 120 - simulatedScrollLeft,
          width: scaledWidth,
          height: scaledHeight,
        });
      }
      if (issueId === "iss_near") {
        return makeDomRect({
          top: nearTargetTop,
          left: 140,
          width: scaledWidth,
          height: scaledHeight,
        });
      }
      return makeDomRect({ top: 0, left: 0, width: 0, height: 0 });
    });

    // 1. Long jump (> 2400px) -> instant scrollTo + 2-frame +180px residual correction before block-pulse
    rerender(
      <DocxOriginalPane
        sessionId="sess_long_doc"
        blocks={blocks}
        issues={issues}
        selectedIssueId="iss_far"
        blockRefs={externalBlockRefs}
        onSelectIssue={vi.fn()}
        onSaveBlockEdit={vi.fn().mockResolvedValue(null)}
      />
    );

    expect(scrollIntoViewSpy).not.toHaveBeenCalled();
    expect(viewportScrollToSpy).toHaveBeenCalledTimes(1);
    expect(viewportScrollToSpy).toHaveBeenLastCalledWith({
      top: expectedFirstTop,
      left: 0,
      behavior: "instant",
    });
    // Pulse must NOT fire before 2-frame residual stabilization completes
    expect(blockFar.classList.contains("block-pulse")).toBe(false);

    // Frame 1: stabilization frame, still no second scrollTo and no pulse yet
    flushOneFrame();
    expect(viewportScrollToSpy).toHaveBeenCalledTimes(1);
    expect(blockFar.classList.contains("block-pulse")).toBe(false);

    // Frame 2: detects +180px residual drift (> 24px), applies instant correction, THEN triggers block-pulse
    flushOneFrame();
    expect(viewportScrollToSpy).toHaveBeenCalledTimes(2);
    expect(viewportScrollToSpy).toHaveBeenLastCalledWith({
      top: expectedCorrectedTop,
      left: 0,
      behavior: "instant",
    });
    expect(blockFar.classList.contains("block-pulse")).toBe(true);
    expect(scrollIntoViewSpy).not.toHaveBeenCalled();

    // 2. Short jump (deltaY = 300px <= 2400px) -> uses behavior: "smooth"
    viewportScrollToSpy.mockClear();

    rerender(
      <DocxOriginalPane
        sessionId="sess_long_doc"
        blocks={blocks}
        issues={issues}
        selectedIssueId="iss_near"
        blockRefs={externalBlockRefs}
        onSelectIssue={vi.fn()}
        onSaveBlockEdit={vi.fn().mockResolvedValue(null)}
      />
    );

    expect(scrollIntoViewSpy).not.toHaveBeenCalled();
    expect(viewportScrollToSpy).toHaveBeenCalledTimes(1);
    expect(viewportScrollToSpy).toHaveBeenLastCalledWith({
      top: expectedCorrectedTop + nearDeltaY,
      left: 0,
      behavior: "smooth",
    });
    expect(blockNear.classList.contains("block-pulse")).toBe(false);

    // 3. Unmount while rAF stabilization is pending -> cancels rAF and never fires stale pulse
    unmount();
    expect(cancelRafSpy).toHaveBeenCalled();
    flushOneFrame();
    flushOneFrame();
    expect(blockNear.classList.contains("block-pulse")).toBe(false);
  });
});

describe("scrollElementCenteredInContainer", () => {
  afterEach(() => {
    vi.restoreAllMocks();
  });

  function setupMockScrollEnv(opts: {
    vpRect: { top: number; left: number; width: number; height: number };
    scrollHeight?: number;
    scrollWidth?: number;
    initialScrollTop?: number;
    initialScrollLeft?: number;
  }) {
    const container = document.createElement("div");
    const target = document.createElement("span");
    container.appendChild(target);
    document.body.appendChild(container);

    let scrollTop = opts.initialScrollTop ?? 0;
    let scrollLeft = opts.initialScrollLeft ?? 0;

    Object.defineProperty(container, "scrollHeight", {
      configurable: true,
      value: opts.scrollHeight ?? 100000,
    });
    Object.defineProperty(container, "clientHeight", {
      configurable: true,
      value: opts.vpRect.height,
    });
    Object.defineProperty(container, "scrollWidth", {
      configurable: true,
      value: opts.scrollWidth ?? opts.vpRect.width,
    });
    Object.defineProperty(container, "clientWidth", {
      configurable: true,
      value: opts.vpRect.width,
    });
    Object.defineProperty(container, "scrollTop", {
      configurable: true,
      get: () => scrollTop,
      set: (v: number) => {
        scrollTop = v;
      },
    });
    Object.defineProperty(container, "scrollLeft", {
      configurable: true,
      get: () => scrollLeft,
      set: (v: number) => {
        scrollLeft = v;
      },
    });

    vi.spyOn(container, "getBoundingClientRect").mockImplementation(() => makeDomRect(opts.vpRect));

    const scrollToSpy = vi.fn((arg?: ScrollToOptions | number, y?: number) => {
      if (typeof arg === "object" && arg !== null) {
        if (typeof arg.top === "number") scrollTop = arg.top;
        if (typeof arg.left === "number") scrollLeft = arg.left;
      } else if (typeof arg === "number" && typeof y === "number") {
        scrollLeft = arg;
        scrollTop = y;
      }
    });
    container.scrollTo = scrollToSpy as unknown as HTMLElement["scrollTo"];

    let nextRafId = 1;
    const rafQueue = new Map<number, FrameRequestCallback>();
    vi.spyOn(window, "requestAnimationFrame").mockImplementation((cb: FrameRequestCallback) => {
      const id = nextRafId++;
      rafQueue.set(id, cb);
      return id;
    });
    const cancelRafSpy = vi
      .spyOn(window, "cancelAnimationFrame")
      .mockImplementation((id: number) => {
        rafQueue.delete(id);
      });

    const flushOneFrame = () => {
      const batch = Array.from(rafQueue.entries());
      rafQueue.clear();
      for (const [, cb] of batch) {
        cb(performance.now());
      }
    };

    const cleanupDom = () => {
      container.remove();
    };

    return {
      container,
      target,
      scrollToSpy,
      cancelRafSpy,
      flushOneFrame,
      getScrollTop: () => scrollTop,
      getScrollLeft: () => scrollLeft,
      setScrollTop: (v: number) => {
        scrollTop = v;
      },
      cleanupDom,
    };
  }

  it("uses scaled getBoundingClientRect coordinates and switches behavior at > 2400px vs <= 2400px", () => {
    const env = setupMockScrollEnv({
      vpRect: { top: 100, left: 0, width: 800, height: 600 },
      scrollHeight: 100000,
    });
    try {
      const scaledTargetHeight = 20 * 1.25; // 25px
      const centeredTop = 100 + (600 - scaledTargetHeight) / 2; // 387.5

      // Exact boundary: deltaY === 2400 -> "smooth"
      vi.spyOn(env.target, "getBoundingClientRect").mockImplementation(() =>
        makeDomRect({
          top: centeredTop + 2400 - env.getScrollTop(),
          left: 100,
          width: 80,
          height: scaledTargetHeight,
        })
      );
      const cancel1 = scrollElementCenteredInContainer(env.container, env.target);
      expect(env.scrollToSpy).toHaveBeenLastCalledWith({
        top: 2400,
        left: 0,
        behavior: "smooth",
      });
      cancel1();

      // Just over boundary: deltaY === 2401 -> "instant"
      env.setScrollTop(0);
      env.scrollToSpy.mockClear();
      vi.spyOn(env.target, "getBoundingClientRect").mockImplementation(() =>
        makeDomRect({
          top: centeredTop + 2401 - env.getScrollTop(),
          left: 100,
          width: 80,
          height: scaledTargetHeight,
        })
      );
      const cancel2 = scrollElementCenteredInContainer(env.container, env.target);
      expect(env.scrollToSpy).toHaveBeenLastCalledWith({
        top: 2401,
        left: 0,
        behavior: "instant",
      });
      cancel2();

      // Custom threshold option
      env.setScrollTop(0);
      env.scrollToSpy.mockClear();
      vi.spyOn(env.target, "getBoundingClientRect").mockImplementation(() =>
        makeDomRect({
          top: centeredTop + 600 - env.getScrollTop(),
          left: 100,
          width: 80,
          height: scaledTargetHeight,
        })
      );
      const cancel3 = scrollElementCenteredInContainer(env.container, env.target, {
        instantThresholdPx: 500,
      });
      expect(env.scrollToSpy).toHaveBeenLastCalledWith({
        top: 600,
        left: 0,
        behavior: "instant",
      });
      cancel3();
    } finally {
      env.cleanupDom();
    }
  });

  it("adjusts scrollLeft only when target is horizontally out of view", () => {
    const env = setupMockScrollEnv({
      vpRect: { top: 0, left: 50, width: 800, height: 600 },
      scrollHeight: 5000,
      scrollWidth: 1800,
      initialScrollLeft: 40,
    });
    try {
      // Case 1: Target horizontally inside [50, 850] -> preserves existing scrollLeft (40)
      vi.spyOn(env.target, "getBoundingClientRect").mockReturnValue(
        makeDomRect({ top: 300, left: 200, width: 100, height: 20 })
      );
      const cancel1 = scrollElementCenteredInContainer(env.container, env.target);
      expect(env.scrollToSpy).toHaveBeenLastCalledWith({
        top: 10,
        left: 40,
        behavior: "smooth",
      });
      cancel1();

      // Case 2: Target overflows right edge (left=1100, right=1180 > 850) -> centers horizontally
      // deltaX = (1100 - 50) - (800 - 80) / 2 = 1050 - 360 = 690 -> nextLeft = 40 + 690 = 730
      env.scrollToSpy.mockClear();
      vi.spyOn(env.target, "getBoundingClientRect").mockReturnValue(
        makeDomRect({ top: 300, left: 1100, width: 80, height: 20 })
      );
      const cancel2 = scrollElementCenteredInContainer(env.container, env.target);
      expect(env.scrollToSpy).toHaveBeenLastCalledWith({
        top: 20,
        left: 730,
        behavior: "smooth",
      });
      cancel2();

      // Case 3: Target overflows left edge (left=-150 < 50) -> scrolls back toward left
      // current scrollLeft = 730, deltaX = (-150 - 50) - (800 - 80) / 2 = -560 -> nextLeft = 170
      env.scrollToSpy.mockClear();
      vi.spyOn(env.target, "getBoundingClientRect").mockReturnValue(
        makeDomRect({ top: 300, left: -150, width: 80, height: 20 })
      );
      const cancel3 = scrollElementCenteredInContainer(env.container, env.target);
      expect(env.scrollToSpy).toHaveBeenLastCalledWith({
        top: 30,
        left: 170,
        behavior: "smooth",
      });
      cancel3();
    } finally {
      env.cleanupDom();
    }
  });

  it("performs 2-frame residual > 24px correction before onSettled, ignores <= 24px, and preserves in-progress smooth scroll", () => {
    const env = setupMockScrollEnv({
      vpRect: { top: 0, left: 0, width: 800, height: 600 },
      scrollHeight: 100000,
    });
    try {
      const events: string[] = [];
      let driftPx = 0;
      const docTop = 20000;
      const targetHeight = 20;
      const expectedFirstTop = docTop - (600 - targetHeight) / 2; // 19710

      env.scrollToSpy.mockImplementation((arg?: ScrollToOptions | number) => {
        if (typeof arg === "object" && arg !== null && typeof arg.top === "number") {
          env.setScrollTop(arg.top);
          events.push(`scroll:${arg.behavior}:${arg.top}`);
        }
        if (events.length === 1) {
          driftPx = 180; // layout shift > 24px
        }
      });

      vi.spyOn(env.target, "getBoundingClientRect").mockImplementation(() =>
        makeDomRect({
          top: docTop - env.getScrollTop() + driftPx,
          left: 100,
          width: 60,
          height: targetHeight,
        })
      );

      scrollElementCenteredInContainer(env.container, env.target, {
        onSettled: () => events.push("settled"),
      });

      expect(events).toEqual([`scroll:instant:${expectedFirstTop}`]);
      env.flushOneFrame();
      expect(events).toEqual([`scroll:instant:${expectedFirstTop}`]);
      env.flushOneFrame();
      expect(events).toEqual([
        `scroll:instant:${expectedFirstTop}`,
        `scroll:instant:${expectedFirstTop + 180}`,
        "settled",
      ]);

      // Small residual (<= 24px) must NOT issue a second scrollTo, but still invokes onSettled
      events.length = 0;
      driftPx = 0;
      env.setScrollTop(0);
      env.scrollToSpy.mockImplementation((arg?: ScrollToOptions | number) => {
        if (typeof arg === "object" && arg !== null && typeof arg.top === "number") {
          env.setScrollTop(arg.top);
          events.push(`scroll:${arg.behavior}:${arg.top}`);
        }
        if (events.length === 1) {
          driftPx = 24; // exact boundary: <= 24px, no correction needed
        }
      });
      scrollElementCenteredInContainer(env.container, env.target, {
        onSettled: () => events.push("settled"),
      });
      env.flushOneFrame();
      env.flushOneFrame();
      expect(events).toEqual([`scroll:instant:${expectedFirstTop}`, "settled"]);

      // Smooth scroll still mid-animation at Frame 2 (no layout drift) must NOT snap with "instant"
      events.length = 0;
      env.setScrollTop(0);
      const smoothDocTop = 600; // deltaY = 600 - 290 = 310 <= 2400 -> smooth
      env.scrollToSpy.mockImplementation((arg?: ScrollToOptions | number) => {
        if (typeof arg === "object" && arg !== null && typeof arg.top === "number") {
          // Simulate browser smooth scroll only advancing 60px by Frame 2 (not yet at 310)
          env.setScrollTop(60);
          events.push(`scroll:${arg.behavior}:${arg.top}`);
        }
      });
      vi.spyOn(env.target, "getBoundingClientRect").mockImplementation(() =>
        makeDomRect({
          top: smoothDocTop - env.getScrollTop(),
          left: 100,
          width: 60,
          height: targetHeight,
        })
      );
      scrollElementCenteredInContainer(env.container, env.target, {
        onSettled: () => events.push("settled"),
      });
      env.flushOneFrame();
      env.flushOneFrame();
      expect(events).toEqual(["scroll:smooth:310", "settled"]);
    } finally {
      env.cleanupDom();
    }
  });

  it("cleanup cancels scheduled animation frames and prevents residual correction or onSettled", () => {
    const env = setupMockScrollEnv({
      vpRect: { top: 0, left: 0, width: 800, height: 600 },
      scrollHeight: 100000,
    });
    try {
      const onSettled = vi.fn();
      vi.spyOn(env.target, "getBoundingClientRect").mockReturnValue(
        makeDomRect({ top: 30000, left: 100, width: 60, height: 20 })
      );

      // Cancel before Frame 1
      const cleanup1 = scrollElementCenteredInContainer(env.container, env.target, { onSettled });
      expect(env.scrollToSpy).toHaveBeenCalledTimes(1);
      cleanup1();
      expect(env.cancelRafSpy).toHaveBeenCalledTimes(1);
      env.flushOneFrame();
      env.flushOneFrame();
      expect(env.scrollToSpy).toHaveBeenCalledTimes(1);
      expect(onSettled).not.toHaveBeenCalled();

      // Cancel between Frame 1 and Frame 2
      env.scrollToSpy.mockClear();
      env.cancelRafSpy.mockClear();
      const cleanup2 = scrollElementCenteredInContainer(env.container, env.target, { onSettled });
      expect(env.scrollToSpy).toHaveBeenCalledTimes(1);
      env.flushOneFrame(); // schedules Frame 2
      cleanup2(); // cancels Frame 2
      expect(env.cancelRafSpy).toHaveBeenCalledTimes(1);
      env.flushOneFrame();
      expect(env.scrollToSpy).toHaveBeenCalledTimes(1);
      expect(onSettled).not.toHaveBeenCalled();
    } finally {
      env.cleanupDom();
    }
  });
});

describe("PdfPreviewPane", () => {
  const originalFetch = globalThis.fetch;

  beforeEach(() => {
    getDocumentMock.mockReset();
  });

  afterEach(() => {
    globalThis.fetch = originalFetch;
    vi.restoreAllMocks();
  });

  it("configures a local non-CDN workerSrc, renders pages, shows stale editCursor banner, and destroys loadingTask on unmount", async () => {
    // Verify strictly local Vite worker URL (never public CDN)
    expect(pdfWorkerSrcHolder.workerSrc).toBeTruthy();
    expect(pdfWorkerSrcHolder.workerSrc).not.toMatch(
      /^https?:\/\/(cdn|unpkg|jsdelivr|cdnjs|fonts\.googleapis)/i
    );

    const fetchMock = vi.fn().mockResolvedValue(makeBinaryResponse(200));
    globalThis.fetch = fetchMock as unknown as typeof fetch;

    const destroyMock = vi.fn().mockResolvedValue(undefined);
    const renderMock = vi.fn(() => ({
      promise: Promise.resolve(),
      cancel: vi.fn(),
    }));
    const mockPage = {
      getViewport: ({ scale }: { scale: number }) => ({
        width: 595 * scale,
        height: 842 * scale,
      }),
      render: renderMock,
    };
    const mockDoc = {
      numPages: 3,
      getPage: vi.fn().mockResolvedValue(mockPage),
    };
    getDocumentMock.mockImplementation(() => ({
      promise: Promise.resolve(mockDoc),
      destroy: destroyMock,
    }));

    // Stub canvas 2D context in jsdom
    vi.spyOn(HTMLCanvasElement.prototype, "getContext").mockReturnValue(
      {} as CanvasRenderingContext2D
    );

    const { rerender, unmount } = render(
      <PdfPreviewPane sessionId="sess_pdf_1" editCursor={2} />
    );

    await waitFor(() => {
      expect(screen.getByText("/ 3")).toBeInTheDocument();
    });
    expect(screen.queryByTestId("pdf-stale-banner")).not.toBeInTheDocument();

    // Advance editCursor -> shows stale banner
    rerender(<PdfPreviewPane sessionId="sess_pdf_1" editCursor={3} />);
    expect(screen.getByTestId("pdf-stale-banner")).toHaveTextContent(
      "文档已更新，点击刷新 1:1 打印版"
    );

    // Clicking refresh re-fetches preview.pdf and clears stale banner
    fireEvent.click(screen.getByRole("button", { name: /刷新 1:1 打印版/ }));
    await waitFor(() => {
      expect(fetchMock).toHaveBeenCalledTimes(2);
    });
    await waitFor(() => {
      expect(screen.queryByTestId("pdf-stale-banner")).not.toBeInTheDocument();
    });

    unmount();
    expect(destroyMock).toHaveBeenCalled();
  });

  it("displays Chinese HTTP 503 LibreOffice unavailable message with fallback action", async () => {
    globalThis.fetch = vi
      .fn()
      .mockResolvedValue(
        makeBinaryResponse(503, {
          detail: "未检测到 LibreOffice (soffice)，暂不支持 1:1 PDF 转换。",
        })
      ) as unknown as typeof fetch;

    const onFallback = vi.fn();
    render(
      <PdfPreviewPane
        sessionId="sess_503"
        editCursor={0}
        onFallbackToSimplified={onFallback}
        fallbackLabel="返回原版纸面"
      />
    );

    expect(await screen.findByText("1:1 打印版暂不可用")).toBeInTheDocument();
    expect(
      screen.getByText("未检测到 LibreOffice (soffice)，暂不支持 1:1 PDF 转换。")
    ).toBeInTheDocument();

    fireEvent.click(screen.getByRole("button", { name: "返回原版纸面" }));
    expect(onFallback).toHaveBeenCalledTimes(1);
  });

  it("serializes concurrent page.render() calls on the same canvas during zoom changes without showing a render error", async () => {
    globalThis.fetch = vi.fn().mockResolvedValue(makeBinaryResponse(200)) as unknown as typeof fetch;

    let inFlightCanvas: HTMLCanvasElement | null = null;
    let firstCancelReject!: (err: Error) => void;
    let firstTaskCancelled = false;
    let overlapDetected = false;
    let renderCallCount = 0;

    const renderMock = vi.fn(({ canvas }: { canvas: HTMLCanvasElement }) => {
      if (inFlightCanvas === canvas) {
        overlapDetected = true;
        // Reproduce pdfjs-dist v6 runtime error when two renders overlap on the same canvas
        const overlapErr = new Error(
          "Cannot use the same canvas during multiple render() operations."
        );
        return {
          promise: Promise.reject(overlapErr),
          cancel: vi.fn(),
        };
      }
      renderCallCount += 1;
      inFlightCanvas = canvas;

      if (renderCallCount === 1) {
        const promise = new Promise<void>((_resolve, reject) => {
          firstCancelReject = reject;
        });
        return {
          promise,
          cancel: vi.fn(() => {
            firstTaskCancelled = true;
            // Settle asynchronously just like PDF.js worker cancellation
            setTimeout(() => {
              inFlightCanvas = null;
              const cancelErr = new Error("Rendering cancelled");
              cancelErr.name = "RenderingCancelledException";
              firstCancelReject(cancelErr);
            }, 25);
          }),
        };
      }

      const promise = Promise.resolve().then(() => {
        inFlightCanvas = null;
      });
      return {
        promise,
        cancel: vi.fn(),
      };
    });

    const mockPage = {
      getViewport: ({ scale }: { scale: number }) => ({
        width: 595 * scale,
        height: 842 * scale,
      }),
      render: renderMock,
    };
    const mockDoc = {
      numPages: 1,
      getPage: vi.fn().mockResolvedValue(mockPage),
    };
    const destroyMock = vi.fn().mockResolvedValue(undefined);
    getDocumentMock.mockImplementation(() => ({
      promise: Promise.resolve(mockDoc),
      destroy: destroyMock,
    }));

    vi.spyOn(HTMLCanvasElement.prototype, "getContext").mockReturnValue(
      {} as CanvasRenderingContext2D
    );

    const { unmount } = render(
      <PdfPreviewPane sessionId="sess_concurrent_pdf" editCursor={0} />
    );

    // Wait for first render to start and remain in flight
    await waitFor(() => {
      expect(renderMock).toHaveBeenCalledTimes(1);
    });

    // Trigger zoom change while first render is still in flight
    fireEvent.click(screen.getByRole("button", { name: "125%" }));

    // Second render must wait until first task cancels and settles, then succeed cleanly
    await waitFor(() => {
      expect(firstTaskCancelled).toBe(true);
      expect(renderMock).toHaveBeenCalledTimes(2);
    });

    expect(overlapDetected).toBe(false);
    expect(screen.queryByText(/渲染失败/)).not.toBeInTheDocument();

    unmount();
    expect(destroyMock).toHaveBeenCalled();
  });
});

