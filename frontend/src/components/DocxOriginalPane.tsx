import {
  AlertTriangle,
  BookmarkPlus,
  Check,
  EyeOff,
  FileWarning,
  Loader2,
  RefreshCw,
  ShieldAlert,
  X,
} from "lucide-react";
import { renderAsync } from "docx-preview";
import {
  useCallback,
  useEffect,
  useMemo,
  useRef,
  useState,
  type MutableRefObject,
} from "react";
import { getPreviewDocxUrl } from "../api/client";
import type { DocumentBlock, ReviewIssue } from "../api/types";
import { mapDocxDomToBlocks } from "../utils/docxDomMapper";
import { applyBlockHighlights, patchBlockDomText } from "../utils/domHighlighter";
import { classifyIssueTone } from "../utils/highlight";
import { scrollElementCenteredInContainer } from "../utils/scrollHelper";

export type DocxZoomMode = 0.75 | 1 | 1.25 | "fit";
export type DocxIssueAction = "accept" | "ignore" | "whitelist";

export interface DocxOriginalPaneProps {
  sessionId: string;
  blocks: DocumentBlock[];
  issues: ReviewIssue[];
  selectedIssueId: string | null;
  pulsingBlockId?: string | null;
  /** Kept for DocumentPane prop parity; DocxOriginalPane owns viewport-relative scroll and intentionally does not register scaled DOM nodes for parent scrollIntoView. */
  blockRefs?: MutableRefObject<Record<string, HTMLElement | null>>;
  editCursor?: number;
  isReviewing?: boolean;
  busyIssueId?: string | null;
  busyBlockId?: string | null;
  recheckingBlockId?: string | null;
  warnings?: string[];
  hasTrackedChanges?: boolean;
  onSelectIssue: (issue: ReviewIssue) => void;
  onAcceptIssue?: (issue: ReviewIssue) => Promise<boolean>;
  onIgnoreIssue?: (issue: ReviewIssue) => Promise<boolean>;
  onWhitelistIssue?: (issue: ReviewIssue) => Promise<boolean>;
  onIssueAction?: (action: DocxIssueAction, issue: ReviewIssue) => Promise<boolean>;
  onSaveBlockEdit: (blockId: string, newText: string) => Promise<string | null>;
  onRecheckBlock?: (blockId: string) => Promise<void> | void;
  onFallbackToSimplified?: () => void;
}

interface FloatingAnchor {
  top: number;
  left: number;
}

interface PopoverState {
  blockId: string;
  issueIds: string[];
  anchor: FloatingAnchor;
}

interface EditorState {
  blockId: string;
  anchor: FloatingAnchor;
}

interface BlockNoticeState {
  blockId: string;
  message: string;
  anchor: FloatingAnchor;
}

const DEFAULT_A4_WIDTH_PX = 794;
const POPOVER_WIDTH_PX = 360;
const EDITOR_WIDTH_PX = 460;

const ZOOM_OPTIONS: ReadonlyArray<{ value: DocxZoomMode; label: string }> = [
  { value: 0.75, label: "75%" },
  { value: 1, label: "100%" },
  { value: 1.25, label: "125%" },
  { value: "fit", label: "适应宽度" },
];

const SOURCE_LABELS: Record<ReviewIssue["source"], string> = {
  lexicon: "本地词库",
  hard_rule: "硬规范",
  llm: "大模型",
  hybrid: "综合校验",
};

async function parsePreviewError(response: Response): Promise<string> {
  const contentType = response.headers.get("content-type") ?? "";
  try {
    if (contentType.includes("application/json")) {
      const data = (await response.json()) as { detail?: unknown; message?: unknown };
      if (typeof data.detail === "string" && data.detail.trim()) {
        return data.detail.trim();
      }
      if (typeof data.message === "string" && data.message.trim()) {
        return data.message.trim();
      }
    }
    const text = (await response.text()).trim();
    if (text) {
      return text;
    }
  } catch {
    // Fall back to status message below.
  }
  return response.statusText || `加载原版纸面失败 (HTTP ${response.status})`;
}

function collectBlobUrls(bodyEl: HTMLElement | null, styleEl: HTMLElement | null): string[] {
  const urls = new Set<string>();
  if (bodyEl) {
    for (const img of bodyEl.querySelectorAll<HTMLImageElement>('img[src^="blob:"]')) {
      if (img.src) {
        urls.add(img.src);
      }
    }
    for (const svgImg of bodyEl.querySelectorAll("image")) {
      const href =
        svgImg.getAttribute("href") ??
        svgImg.getAttributeNS("http://www.w3.org/1999/xlink", "href");
      if (href && href.startsWith("blob:")) {
        urls.add(href);
      }
    }
  }
  if (styleEl && styleEl.textContent) {
    const matches = styleEl.textContent.match(/blob:[^\s'")]+/g);
    if (matches) {
      for (const m of matches) {
        urls.add(m);
      }
    }
  }
  return Array.from(urls);
}

function revokeBlobUrls(urls: string[]): void {
  if (typeof URL === "undefined" || typeof URL.revokeObjectURL !== "function") {
    return;
  }
  for (const url of urls) {
    try {
      URL.revokeObjectURL(url);
    } catch {
      // Ignore already-revoked object URLs.
    }
  }
}

function buildBlockHighlightSignature(
  blockText: string,
  blockIssues: ReviewIssue[],
  selectedIssueId: string | null
): string {
  const parts: string[] = [blockText];
  for (const iss of blockIssues) {
    if (iss.status !== "pending" || iss.is_paragraph_level) {
      continue;
    }
    const isSel = selectedIssueId === iss.issue_id ? "1" : "0";
    parts.push(
      `${iss.issue_id}:${iss.start_offset}-${iss.end_offset}:${iss.source}:${iss.category}:${isSel}`
    );
  }
  return parts.join("|");
}

function findHighlightSpanByIssueId(
  root: HTMLElement | null,
  issueId: string
): HTMLElement | null {
  if (!root) {
    return null;
  }
  const active = root.querySelector<HTMLElement>(
    'span[data-issue-highlight="true"][data-active="true"]'
  );
  if (active) {
    return active;
  }
  const spans = root.querySelectorAll<HTMLElement>('span[data-issue-highlight="true"]');
  for (const sp of spans) {
    const ids = sp.getAttribute("data-issue-ids")?.split(",") ?? [];
    if (sp.getAttribute("data-issue-id") === issueId || ids.includes(issueId)) {
      return sp;
    }
  }
  return null;
}

export function DocxOriginalPane({
  sessionId,
  blocks,
  issues,
  selectedIssueId,
  pulsingBlockId = null,
  isReviewing = false,
  busyIssueId = null,
  busyBlockId = null,
  recheckingBlockId = null,
  warnings = [],
  hasTrackedChanges = false,
  onSelectIssue,
  onAcceptIssue,
  onIgnoreIssue,
  onWhitelistIssue,
  onIssueAction,
  onSaveBlockEdit,
  onRecheckBlock,
  onFallbackToSimplified,
}: DocxOriginalPaneProps) {
  const [status, setStatus] = useState<"loading" | "ready" | "error">("loading");
  const [errorMessage, setErrorMessage] = useState<string | null>(null);
  const [pageCount, setPageCount] = useState(0);
  const [renderVersion, setRenderVersion] = useState(0);
  const [reloadNonce, setReloadNonce] = useState(0);

  const [zoomMode, setZoomMode] = useState<DocxZoomMode>("fit");
  const [viewportWidth, setViewportWidth] = useState(900);
  const [naturalPageWidth, setNaturalPageWidth] = useState(DEFAULT_A4_WIDTH_PX);
  const [naturalContentHeight, setNaturalContentHeight] = useState(0);

  const [popover, setPopover] = useState<PopoverState | null>(null);
  const [editor, setEditor] = useState<EditorState | null>(null);
  const [draftText, setDraftText] = useState("");
  const [editorError, setEditorError] = useState<string | null>(null);
  const [blockNotice, setBlockNotice] = useState<BlockNoticeState | null>(null);

  const viewportRef = useRef<HTMLDivElement | null>(null);
  const overlayStageRef = useRef<HTMLDivElement | null>(null);
  const scaleHostRef = useRef<HTMLDivElement | null>(null);
  const bodyRef = useRef<HTMLDivElement | null>(null);
  const styleRef = useRef<HTMLDivElement | null>(null);

  const renderSeqRef = useRef(0);
  const blobUrlsRef = useRef<string[]>([]);
  const blockMapRef = useRef<Map<string, HTMLElement>>(new Map());
  const lastRenderedTextRef = useRef<Map<string, string>>(new Map());
  const highlightSigRef = useRef<Map<string, string>>(new Map());
  const lastInternalSelectRef = useRef<string | null>(null);
  const internalPulseElRef = useRef<HTMLElement | null>(null);
  const internalPulseTimerRef = useRef<ReturnType<typeof setTimeout> | null>(null);

  const blocksById = useMemo(() => {
    const map = new Map<string, DocumentBlock>();
    for (const blk of blocks) {
      map.set(blk.block_id, blk);
    }
    return map;
  }, [blocks]);

  const issuesByBlock = useMemo(() => {
    const map = new Map<string, ReviewIssue[]>();
    for (const iss of issues) {
      const existing = map.get(iss.block_id);
      if (existing) {
        existing.push(iss);
      } else {
        map.set(iss.block_id, [iss]);
      }
    }
    return map;
  }, [issues]);

  const issuesById = useMemo(() => {
    const map = new Map<string, ReviewIssue>();
    for (const iss of issues) {
      map.set(iss.issue_id, iss);
    }
    return map;
  }, [issues]);

  // Keep latest props in refs so renderAsync effect only runs on sessionId / manual reload
  const latestBlocksRef = useRef(blocks);
  latestBlocksRef.current = blocks;
  const latestSelectedIssueIdRef = useRef(selectedIssueId);
  latestSelectedIssueIdRef.current = selectedIssueId;
  const latestBlocksByIdRef = useRef(blocksById);
  latestBlocksByIdRef.current = blocksById;
  const latestIssuesByIdRef = useRef(issuesById);
  latestIssuesByIdRef.current = issuesById;
  const latestIsReviewingRef = useRef(isReviewing);
  latestIsReviewingRef.current = isReviewing;
  const latestOnSelectIssueRef = useRef(onSelectIssue);
  latestOnSelectIssueRef.current = onSelectIssue;

  const effectiveScale = useMemo(() => {
    if (zoomMode === "fit") {
      const usableWidth = Math.max(320, viewportWidth - 48);
      const ratio = usableWidth / Math.max(320, naturalPageWidth);
      return Math.max(0.5, Math.min(1.25, Number(ratio.toFixed(3))));
    }
    return zoomMode;
  }, [zoomMode, viewportWidth, naturalPageWidth]);

  const computeAnchor = useCallback(
    (targetEl: HTMLElement, cardWidth: number): FloatingAnchor => {
      const stageEl = overlayStageRef.current;
      if (!stageEl) {
        return { top: 24, left: 24 };
      }
      const stageRect = stageEl.getBoundingClientRect();
      const targetRect = targetEl.getBoundingClientRect();
      const rawTop = targetRect.bottom - stageRect.top + 8;
      const rawLeft = targetRect.left - stageRect.left;
      const maxLeft = Math.max(12, stageEl.clientWidth - cardWidth - 16);
      return {
        top: Math.max(12, rawTop),
        left: Math.max(12, Math.min(rawLeft, maxLeft)),
      };
    },
    []
  );

  const clearInternalPulse = useCallback(() => {
    if (internalPulseTimerRef.current) {
      clearTimeout(internalPulseTimerRef.current);
      internalPulseTimerRef.current = null;
    }
    if (internalPulseElRef.current) {
      internalPulseElRef.current.classList.remove("block-pulse");
      internalPulseElRef.current = null;
    }
  }, []);

  const triggerBlockPulse = useCallback(
    (blockEl: HTMLElement) => {
      clearInternalPulse();
      blockEl.classList.remove("block-pulse");
      // Force reflow so repeated clicks on the same block restart the keyframe animation.
      void blockEl.offsetWidth;
      blockEl.classList.add("block-pulse");
      internalPulseElRef.current = blockEl;
      internalPulseTimerRef.current = setTimeout(() => {
        if (internalPulseElRef.current === blockEl) {
          blockEl.classList.remove("block-pulse");
          internalPulseElRef.current = null;
        }
        internalPulseTimerRef.current = null;
      }, 1350);
    },
    [clearInternalPulse]
  );

  // Track viewport width for "fit width" zoom
  useEffect(() => {
    const vp = viewportRef.current;
    if (!vp) {
      return;
    }
    const updateWidth = () => {
      if (vp.clientWidth > 0) {
        setViewportWidth(vp.clientWidth);
      }
    };
    updateWidth();
    if (typeof ResizeObserver === "undefined") {
      return;
    }
    const observer = new ResizeObserver(() => updateWidth());
    observer.observe(vp);
    return () => observer.disconnect();
  }, []);

  // Track unscaled rendered height so the scaled wrapper keeps accurate scroll height
  useEffect(() => {
    if (status !== "ready") {
      return;
    }
    const host = scaleHostRef.current;
    if (!host) {
      return;
    }
    const updateSize = () => {
      setNaturalContentHeight(host.offsetHeight);
      const firstPage = host.querySelector<HTMLElement>("section.docx");
      if (firstPage && firstPage.offsetWidth > 0) {
        setNaturalPageWidth(firstPage.offsetWidth);
      }
    };
    updateSize();
    if (typeof ResizeObserver === "undefined") {
      return;
    }
    const observer = new ResizeObserver(() => updateSize());
    observer.observe(host);
    return () => observer.disconnect();
  }, [status, renderVersion]);

  // Cancel open inline editor when streaming review begins
  useEffect(() => {
    if (isReviewing) {
      setEditor(null);
      setEditorError(null);
    }
  }, [isReviewing]);

  // Close popover or editor on Escape
  useEffect(() => {
    if (!popover && !editor) {
      return;
    }
    const handleKeyDown = (e: KeyboardEvent) => {
      if (e.key === "Escape") {
        if (editor) {
          setEditor(null);
          setEditorError(null);
        } else if (popover) {
          setPopover(null);
        }
      }
    };
    document.addEventListener("keydown", handleKeyDown);
    return () => document.removeEventListener("keydown", handleKeyDown);
  }, [popover, editor]);

  const clearCommittedRender = useCallback(() => {
    clearInternalPulse();
    blockMapRef.current.clear();
    lastRenderedTextRef.current.clear();
    highlightSigRef.current.clear();
    lastInternalSelectRef.current = null;
    if (blobUrlsRef.current.length > 0) {
      revokeBlobUrls(blobUrlsRef.current);
      blobUrlsRef.current = [];
    }
    if (bodyRef.current) {
      bodyRef.current.replaceChildren();
    }
    if (styleRef.current) {
      styleRef.current.replaceChildren();
    }
  }, [clearInternalPulse]);

  // Primary fetch + docx-preview render effect: runs ONLY on sessionId change or explicit reload
  useEffect(() => {
    const seq = ++renderSeqRef.current;
    const controller = new AbortController();

    setStatus("loading");
    setErrorMessage(null);
    setPageCount(0);
    setPopover(null);
    setEditor(null);
    setEditorError(null);
    setBlockNotice(null);

    // Clear prior live DOM/CSSOM and revoke committed blob URLs immediately on load start
    clearCommittedRender();

    const loadAndRender = async () => {
      let tempBody: HTMLDivElement | null = null;
      let tempStyle: HTMLDivElement | null = null;
      const preFetchTextById = new Map(
        latestBlocksRef.current.map((b) => [b.block_id, b.text])
      );

      try {
        const response = await fetch(getPreviewDocxUrl(sessionId), {
          method: "GET",
          cache: "no-store",
          signal: controller.signal,
        });

        if (!response.ok) {
          const detail = await parsePreviewError(response);
          throw new Error(detail);
        }

        const arrayBuffer = await response.arrayBuffer();
        if (controller.signal.aborted || seq !== renderSeqRef.current) {
          return;
        }

        const bodyEl = bodyRef.current;
        const styleEl = styleRef.current;
        if (!bodyEl || !styleEl) {
          return;
        }

        // Render into detached staging containers so stale/overlapping renders can never
        // clobber live DOM or revoke the active session's blob URLs.
        const doc = bodyEl.ownerDocument;
        tempBody = doc.createElement("div");
        tempStyle = doc.createElement("div");

        await renderAsync(arrayBuffer, tempBody, tempStyle, {
          inWrapper: true,
          breakPages: true,
          ignoreLastRenderedPageBreak: false,
          renderHeaders: true,
          renderFooters: true,
          useBase64URL: false,
        });

        const createdBlobs = collectBlobUrls(tempBody, tempStyle);
        const liveBodyEl = bodyRef.current;
        const liveStyleEl = styleRef.current;
        if (
          controller.signal.aborted ||
          seq !== renderSeqRef.current ||
          !liveBodyEl ||
          !liveStyleEl
        ) {
          revokeBlobUrls(createdBlobs);
          return;
        }

        // Atomically commit staged CSS + DOM into live containers
        liveStyleEl.replaceChildren(...Array.from(tempStyle.childNodes));
        liveBodyEl.replaceChildren(...Array.from(tempBody.childNodes));
        tempBody = null;
        tempStyle = null;
        blobUrlsRef.current = createdBlobs;

        const currentBlocks = latestBlocksRef.current;
        const currentBlocksById = latestBlocksByIdRef.current;
        const mapped = mapDocxDomToBlocks(liveBodyEl, currentBlocks);
        blockMapRef.current = mapped;

        for (const [blockId, el] of mapped.entries()) {
          const blk = currentBlocksById.get(blockId);
          if (!blk) {
            continue;
          }
          const preFetchText = preFetchTextById.get(blockId);
          if (preFetchText !== undefined && preFetchText !== blk.text) {
            // Reconcile edits applied while preview.docx fetch/renderAsync was in flight.
            // patchBlockDomText safely no-ops if preview.docx already reflected the edit.
            patchBlockDomText(el, blk.text);
          }
          lastRenderedTextRef.current.set(blockId, blk.text);
        }

        const pages = liveBodyEl.querySelectorAll<HTMLElement>("section.docx");
        setPageCount(pages.length);
        if (pages.length > 0 && pages[0].offsetWidth > 0) {
          setNaturalPageWidth(pages[0].offsetWidth);
        }
        if (scaleHostRef.current) {
          setNaturalContentHeight(scaleHostRef.current.offsetHeight);
        }

        setStatus("ready");
        setRenderVersion((v) => v + 1);
      } catch (err) {
        if (tempBody || tempStyle) {
          revokeBlobUrls(collectBlobUrls(tempBody, tempStyle));
        }
        if (controller.signal.aborted || seq !== renderSeqRef.current) {
          return;
        }
        clearCommittedRender();
        const message =
          err instanceof Error && err.message
            ? err.message
            : "原版纸面渲染失败，请重试或切换至精简审校视图。";
        setErrorMessage(message);
        setStatus("error");
      }
    };

    void loadAndRender();

    return () => {
      controller.abort();
      clearCommittedRender();
    };
  }, [sessionId, reloadNonce, clearCommittedRender]);

  // Incremental DOM patching + highlight synchronization (never triggers full renderAsync!)
  useEffect(() => {
    if (status !== "ready" || renderVersion === 0) {
      return;
    }

    const mapped = blockMapRef.current;
    if (mapped.size === 0 && bodyRef.current && blocks.length > 0) {
      // In case blocks arrived asynchronously after renderAsync finished
      blockMapRef.current = mapDocxDomToBlocks(bodyRef.current, blocks);
    }

    for (const block of blocks) {
      const el = blockMapRef.current.get(block.block_id);
      if (!el || !el.isConnected) {
        continue;
      }

      const prevText = lastRenderedTextRef.current.get(block.block_id);
      let textPatched = false;
      if (prevText !== undefined && prevText !== block.text) {
        patchBlockDomText(el, block.text);
        lastRenderedTextRef.current.set(block.block_id, block.text);
        textPatched = true;
      } else if (prevText === undefined) {
        lastRenderedTextRef.current.set(block.block_id, block.text);
      }

      const blockIssues = issuesByBlock.get(block.block_id) ?? [];
      const nextSig = buildBlockHighlightSignature(block.text, blockIssues, selectedIssueId);
      const prevSig = highlightSigRef.current.get(block.block_id);

      if (textPatched || prevSig !== nextSig) {
        applyBlockHighlights(el, block, blockIssues, selectedIssueId);
        highlightSigRef.current.set(block.block_id, nextSig);
      }
    }
  }, [status, renderVersion, blocks, issuesByBlock, selectedIssueId]);

  // External pulsingBlockId synchronization
  useEffect(() => {
    if (status !== "ready" || !pulsingBlockId) {
      return;
    }
    const el = blockMapRef.current.get(pulsingBlockId);
    if (!el || !el.isConnected) {
      return;
    }
    el.classList.add("block-pulse");
    return () => {
      el.classList.remove("block-pulse");
    };
  }, [status, pulsingBlockId, renderVersion]);

  // Viewport-relative scroll + post-settle pulse when selectedIssueId changes from right-hand issue list
  useEffect(() => {
    if (status !== "ready") {
      return;
    }
    const skip = lastInternalSelectRef.current === selectedIssueId;
    lastInternalSelectRef.current = null;
    if (!selectedIssueId || skip) {
      return;
    }
    const issue = latestIssuesByIdRef.current.get(selectedIssueId);
    if (!issue) {
      return;
    }

    const viewportEl = viewportRef.current;
    const blockEl = blockMapRef.current.get(issue.block_id) ?? null;
    const spanEl = findHighlightSpanByIssueId(bodyRef.current, selectedIssueId);
    const scrollTarget = spanEl ?? blockEl;

    setPopover(null);

    if (!viewportEl || !scrollTarget || !scrollTarget.isConnected) {
      if (blockEl && blockEl.isConnected) {
        triggerBlockPulse(blockEl);
      }
      return;
    }

    return scrollElementCenteredInContainer(viewportEl, scrollTarget, {
      onSettled: () => {
        if (blockEl && blockEl.isConnected) {
          triggerBlockPulse(blockEl);
        }
      },
    });
  }, [status, selectedIssueId, renderVersion, triggerBlockPulse]);

  // Event delegation on rendered docx-preview body (click/keyboard on underlines + dblclick on paragraphs)
  useEffect(() => {
    const bodyEl = bodyRef.current;
    if (!bodyEl) {
      return;
    }

    const openHighlightPopover = (highlightEl: HTMLElement) => {
      const blockId = highlightEl.getAttribute("data-block-id") ?? "";
      const rawIds = highlightEl.getAttribute("data-issue-ids") ?? "";
      const issueIds = rawIds
        .split(",")
        .map((id) => id.trim())
        .filter(Boolean);
      if (!blockId || issueIds.length === 0) {
        return;
      }
      const primaryIssue = latestIssuesByIdRef.current.get(issueIds[0]);
      if (primaryIssue) {
        if (latestSelectedIssueIdRef.current !== primaryIssue.issue_id) {
          lastInternalSelectRef.current = primaryIssue.issue_id;
        }
        latestOnSelectIssueRef.current(primaryIssue);
      }
      setEditor(null);
      setEditorError(null);
      setBlockNotice(null);
      setPopover({
        blockId,
        issueIds,
        anchor: computeAnchor(highlightEl, POPOVER_WIDTH_PX),
      });
    };

    const handleClick = (e: MouseEvent) => {
      const target = e.target as HTMLElement | null;
      if (!target) {
        return;
      }
      const highlightEl = target.closest<HTMLElement>('span[data-issue-highlight="true"]');
      if (highlightEl && bodyEl.contains(highlightEl)) {
        e.preventDefault();
        e.stopPropagation();
        openHighlightPopover(highlightEl);
        return;
      }
      const anchorEl = target.closest<HTMLAnchorElement>("a[href]");
      if (anchorEl && bodyEl.contains(anchorEl)) {
        e.preventDefault();
      }
      setPopover(null);
    };

    const handleKeyDown = (e: KeyboardEvent) => {
      if (e.key !== "Enter" && e.key !== " ") {
        return;
      }
      const target = e.target as HTMLElement | null;
      if (!target) {
        return;
      }
      const highlightEl = target.closest<HTMLElement>('span[data-issue-highlight="true"]');
      if (highlightEl && bodyEl.contains(highlightEl)) {
        e.preventDefault();
        e.stopPropagation();
        openHighlightPopover(highlightEl);
      }
    };

    const handleDoubleClick = (e: MouseEvent) => {
      if (latestIsReviewingRef.current) {
        return;
      }
      const target = e.target as HTMLElement | null;
      if (!target) {
        return;
      }
      const blockEl = target.closest<HTMLElement>("[data-block-id]");
      if (!blockEl || !bodyEl.contains(blockEl)) {
        return;
      }
      const blockId = blockEl.getAttribute("data-block-id");
      if (!blockId) {
        return;
      }
      const block = latestBlocksByIdRef.current.get(blockId);
      if (!block) {
        return;
      }
      e.stopPropagation();
      setPopover(null);

      if (!block.editable) {
        setEditor(null);
        setEditorError(null);
        setBlockNotice({
          blockId,
          message:
            block.block_type === "pdf_page_block"
              ? "PDF 段落为只读审校模式，不支持原位编辑，请导出审校意见汇总表。"
              : block.text.trim() === ""
                ? "该段落为纯图片或图表占位，不支持文本原位编辑。"
                : "该段落为只读状态（含未合并的 Word 修订痕迹），不支持直接改写，请仅定位查看或导出批注/意见表。",
          anchor: computeAnchor(blockEl, EDITOR_WIDTH_PX),
        });
        return;
      }

      setBlockNotice(null);
      setEditorError(null);
      setDraftText(block.text);
      setEditor({
        blockId,
        anchor: computeAnchor(blockEl, EDITOR_WIDTH_PX),
      });
    };

    bodyEl.addEventListener("click", handleClick);
    bodyEl.addEventListener("keydown", handleKeyDown);
    bodyEl.addEventListener("dblclick", handleDoubleClick);

    return () => {
      bodyEl.removeEventListener("click", handleClick);
      bodyEl.removeEventListener("keydown", handleKeyDown);
      bodyEl.removeEventListener("dblclick", handleDoubleClick);
    };
  }, [computeAnchor]);

  const runIssueAction = async (
    action: DocxIssueAction,
    issue: ReviewIssue
  ): Promise<boolean> => {
    if (action === "accept" && onAcceptIssue) {
      return onAcceptIssue(issue);
    }
    if (action === "ignore" && onIgnoreIssue) {
      return onIgnoreIssue(issue);
    }
    if (action === "whitelist" && onWhitelistIssue) {
      return onWhitelistIssue(issue);
    }
    if (onIssueAction) {
      return onIssueAction(action, issue);
    }
    return false;
  };

  const activePopoverIssues = useMemo(() => {
    if (!popover) {
      return [];
    }
    const blockIssues = issuesByBlock.get(popover.blockId) ?? [];
    return blockIssues.filter(
      (iss) => popover.issueIds.includes(iss.issue_id) && iss.status === "pending"
    );
  }, [popover, issuesByBlock]);

  const activePopoverBlock = popover ? blocksById.get(popover.blockId) ?? null : null;
  const activeEditorBlock = editor ? blocksById.get(editor.blockId) ?? null : null;
  const activeEditorHasSuperseded = useMemo(() => {
    if (!activeEditorBlock) {
      return false;
    }
    return (issuesByBlock.get(activeEditorBlock.block_id) ?? []).some(
      (i) => i.status === "superseded"
    );
  }, [activeEditorBlock, issuesByBlock]);

  const handleSaveInlineEdit = async () => {
    if (!activeEditorBlock || isReviewing) {
      return;
    }
    setEditorError(null);
    const err = await onSaveBlockEdit(activeEditorBlock.block_id, draftText);
    if (err) {
      setEditorError(err);
      return;
    }
    setEditor(null);
    setDraftText("");
    setEditorError(null);
  };

  const scaledHeightPx =
    naturalContentHeight > 0 ? Math.ceil(naturalContentHeight * effectiveScale) : undefined;
  const scaledMinWidthPx = Math.ceil((naturalPageWidth + 40) * effectiveScale);

  return (
    <section
      aria-label="原版纸面审校视图"
      className="flex min-h-0 flex-1 flex-col bg-[#f3f5f8]"
    >
      {/* Top control bar */}
      <div className="flex flex-wrap items-center justify-between gap-2 border-b border-slate-200 bg-white/95 px-4 py-2 text-xs text-slate-600">
        <div className="flex flex-wrap items-center gap-3">
          <span className="font-medium text-slate-800">
            原版纸面{pageCount > 0 ? ` · 共 ${pageCount} 页` : ""}
          </span>
          <span className="hidden text-slate-400 sm:inline">双击段落可原位微调</span>
          <div className="flex flex-wrap items-center gap-2.5 text-[11px] text-slate-500">
            <span className="inline-flex items-center gap-1">
              <span className="h-2 w-2 rounded-full bg-red-600" />
              词库/错字
            </span>
            <span className="inline-flex items-center gap-1">
              <span className="h-2 w-2 rounded-full bg-amber-500" />
              硬规范
            </span>
            <span className="inline-flex items-center gap-1">
              <span className="h-2 w-2 rounded-full bg-violet-600" />
              概念/大模型
            </span>
          </div>
        </div>

        <div className="flex items-center gap-1.5">
          <div
            role="group"
            aria-label="纸面缩放比例"
            className="inline-flex items-center rounded-lg border border-slate-200 bg-slate-50 p-0.5"
          >
            {ZOOM_OPTIONS.map((opt) => {
              const active = zoomMode === opt.value;
              return (
                <button
                  key={String(opt.value)}
                  type="button"
                  onClick={() => setZoomMode(opt.value)}
                  aria-pressed={active}
                  className={`rounded-md px-2 py-0.5 text-[11px] font-medium transition ${
                    active
                      ? "bg-white text-blue-700 shadow-xs ring-1 ring-slate-200/80"
                      : "text-slate-600 hover:text-slate-900"
                  }`}
                >
                  {opt.label}
                </button>
              );
            })}
          </div>
          <button
            type="button"
            onClick={() => setReloadNonce((n) => n + 1)}
            disabled={status === "loading"}
            title="重新拉取最新原版纸面"
            className="inline-flex items-center gap-1 rounded-lg border border-slate-200 bg-white px-2 py-1 text-[11px] font-medium text-slate-600 hover:bg-slate-50 hover:text-slate-900 disabled:opacity-50"
          >
            <RefreshCw className={`h-3 w-3 ${status === "loading" ? "animate-spin" : ""}`} />
            刷新版面
          </button>
        </div>
      </div>

      {/* Warnings banner (tracked changes, etc.) */}
      {(hasTrackedChanges || warnings.length > 0) && (
        <div className="border-b border-amber-200 bg-amber-50/90 px-4 py-2 text-xs text-amber-900">
          <div className="mx-auto flex max-w-[960px] items-start gap-2">
            <AlertTriangle className="mt-0.5 h-3.5 w-3.5 shrink-0 text-amber-600" />
            <div className="space-y-0.5">
              {warnings.length > 0 ? (
                warnings.map((w, idx) => <p key={idx}>{w}</p>)
              ) : (
                <p>检测到未合并的 Word 修订痕迹，含修订段落已自动锁定为只读保护模式。</p>
              )}
            </div>
          </div>
        </div>
      )}

      {/* Scrollable A4 desk surface */}
      <div
        ref={viewportRef}
        data-testid="docx-original-viewport"
        onClick={() => {
          setPopover(null);
          setBlockNotice(null);
        }}
        className="workbench-scroll relative min-h-0 flex-1 overflow-auto"
      >
        {status === "loading" && (
          <div className="flex flex-col items-center justify-center gap-2 py-20 text-sm text-slate-500">
            <Loader2 className="h-6 w-6 animate-spin text-blue-600" />
            <span>正在渲染 Word 原版纸面...</span>
          </div>
        )}

        {status === "error" && (
          <div className="mx-auto my-12 max-w-md rounded-xl border border-rose-200 bg-white p-6 text-center shadow-xs">
            <FileWarning className="mx-auto h-8 w-8 text-rose-500" />
            <h2 className="mt-3 text-sm font-semibold text-slate-900">原版纸面加载失败</h2>
            <p className="mt-1.5 text-xs leading-5 text-slate-600">
              {errorMessage || "无法渲染当前文档的原版纸面，可重试或切换至精简审校视图继续审校。"}
            </p>
            <div className="mt-4 flex flex-wrap items-center justify-center gap-2">
              <button
                type="button"
                onClick={() => setReloadNonce((n) => n + 1)}
                className="inline-flex items-center gap-1 rounded-lg border border-slate-200 bg-white px-3 py-1.5 text-xs font-medium text-slate-700 hover:bg-slate-50"
              >
                <RefreshCw className="h-3.5 w-3.5" />
                重新加载
              </button>
              {onFallbackToSimplified && (
                <button
                  type="button"
                  onClick={onFallbackToSimplified}
                  className="inline-flex items-center gap-1 rounded-lg bg-blue-600 px-3 py-1.5 text-xs font-medium text-white hover:bg-blue-700"
                >
                  切换到精简审校
                </button>
              )}
            </div>
          </div>
        )}

        {/* Style container managed exclusively by docx-preview */}
        <div ref={styleRef} className="hidden" aria-hidden="true" />

        {/* Relative stage holding the scaled paper + unscaled crisp overlays */}
        <div
          ref={overlayStageRef}
          className={`relative mx-auto ${status === "ready" ? "block" : "hidden"}`}
          style={{
            minWidth: `${scaledMinWidthPx}px`,
            height: scaledHeightPx ? `${scaledHeightPx}px` : undefined,
          }}
        >
          <div
            ref={scaleHostRef}
            style={{
              transform: `scale(${effectiveScale})`,
              transformOrigin: "top center",
            }}
          >
            {/* Body container managed exclusively by docx-preview + domHighlighter */}
            <div ref={bodyRef} className="docx-original-canvas" />
          </div>

          {/* Floating quick-action popover for clicked wavy underline */}
          {popover && activePopoverBlock && activePopoverIssues.length > 0 && (
            <div
              data-testid="docx-quick-action-popover"
              onClick={(e) => e.stopPropagation()}
              onDoubleClick={(e) => e.stopPropagation()}
              style={{
                top: `${popover.anchor.top}px`,
                left: `${popover.anchor.left}px`,
                width: `${POPOVER_WIDTH_PX}px`,
              }}
              className="absolute z-30 max-w-[calc(100%-24px)] rounded-xl border border-slate-200 bg-white p-3 shadow-xl ring-1 ring-slate-900/5"
            >
              <div className="mb-2 flex items-center justify-between border-b border-slate-100 pb-1.5">
                <span className="text-[11px] font-semibold text-slate-600">
                  快捷处理（{activePopoverIssues.length} 项待处理问题）
                </span>
                <button
                  type="button"
                  aria-label="关闭快捷气泡"
                  onClick={() => setPopover(null)}
                  className="rounded p-0.5 text-slate-400 hover:bg-slate-100 hover:text-slate-600"
                >
                  <X className="h-3.5 w-3.5" />
                </button>
              </div>
              <div className="space-y-2.5">
                {activePopoverIssues.map((iss) => {
                  const tone = classifyIssueTone(iss);
                  const canAccept =
                    activePopoverBlock.editable &&
                    !iss.is_paragraph_level &&
                    Boolean(iss.suggested_text);
                  const isBusy = busyIssueId === iss.issue_id;
                  const actionDisabled = isBusy || isReviewing;
                  return (
                    <div
                      key={iss.issue_id}
                      className="rounded-lg border border-slate-100 bg-slate-50/70 p-2.5"
                    >
                      <div className="flex flex-wrap items-center gap-1.5 text-xs">
                        <span
                          className={`rounded px-1.5 py-0.5 text-[10px] font-semibold ${
                            tone === "lexicon"
                              ? "bg-rose-100 text-rose-700"
                              : tone === "hard_rule"
                                ? "bg-amber-100 text-amber-800"
                                : "bg-violet-100 text-violet-700"
                          }`}
                        >
                          {SOURCE_LABELS[iss.source]}
                        </span>
                        <span className="rounded bg-rose-50 px-1.5 py-0.5 text-rose-700 line-through">
                          {iss.original_text}
                        </span>
                        {iss.suggested_text && (
                          <>
                            <span className="text-slate-400">→</span>
                            <span className="rounded bg-emerald-50 px-1.5 py-0.5 font-medium text-emerald-700">
                              {iss.suggested_text}
                            </span>
                          </>
                        )}
                      </div>
                      {iss.reason && (
                        <p className="mt-1.5 text-xs leading-5 text-slate-600">{iss.reason}</p>
                      )}
                      <div className="mt-2 flex flex-wrap items-center gap-1.5">
                        {canAccept && (
                          <button
                            type="button"
                            disabled={actionDisabled}
                            onClick={async () => {
                              const ok = await runIssueAction("accept", iss);
                              if (ok) {
                                setPopover(null);
                              }
                            }}
                            className="inline-flex items-center gap-1 rounded-md bg-emerald-600 px-2.5 py-1 text-xs font-medium text-white hover:bg-emerald-700 disabled:cursor-not-allowed disabled:opacity-50"
                          >
                            <Check className="h-3 w-3" />
                            替换/采纳
                          </button>
                        )}
                        <button
                          type="button"
                          disabled={actionDisabled}
                          onClick={async () => {
                            const ok = await runIssueAction("ignore", iss);
                            if (ok) {
                              setPopover(null);
                            }
                          }}
                          className="inline-flex items-center gap-1 rounded-md border border-slate-200 bg-white px-2.5 py-1 text-xs font-medium text-slate-700 hover:bg-slate-50 disabled:cursor-not-allowed disabled:opacity-50"
                        >
                          <EyeOff className="h-3 w-3" />
                          忽略
                        </button>
                        {iss.original_text.trim() && (
                          <button
                            type="button"
                            disabled={actionDisabled}
                            onClick={async () => {
                              const ok = await runIssueAction("whitelist", iss);
                              if (ok) {
                                setPopover(null);
                              }
                            }}
                            className="inline-flex items-center gap-1 rounded-md border border-indigo-200 bg-indigo-50/70 px-2.5 py-1 text-xs font-medium text-indigo-700 hover:bg-indigo-100 disabled:cursor-not-allowed disabled:opacity-50"
                          >
                            <BookmarkPlus className="h-3 w-3" />
                            加入白名单
                          </button>
                        )}
                      </div>
                    </div>
                  );
                })}
              </div>
            </div>
          )}

          {/* Floating inline micro-editor for double-clicked editable paragraph */}
          {editor && activeEditorBlock && (
            <div
              data-testid="docx-inline-editor"
              onClick={(e) => e.stopPropagation()}
              onDoubleClick={(e) => e.stopPropagation()}
              style={{
                top: `${editor.anchor.top}px`,
                left: `${editor.anchor.left}px`,
                width: `${EDITOR_WIDTH_PX}px`,
              }}
              className="absolute z-30 max-w-[calc(100%-24px)] rounded-xl border border-blue-300 bg-white p-3.5 shadow-xl ring-1 ring-blue-500/15"
            >
              <div className="mb-2 flex items-center justify-between gap-2">
                <span className="text-xs font-semibold text-slate-700">原位段落微调</span>
                <div className="flex items-center gap-1.5">
                  {activeEditorHasSuperseded && onRecheckBlock && (
                    <button
                      type="button"
                      disabled={
                        recheckingBlockId === activeEditorBlock.block_id || isReviewing
                      }
                      onClick={() => void onRecheckBlock(activeEditorBlock.block_id)}
                      className="inline-flex items-center gap-1 rounded-md border border-blue-200 bg-blue-50/60 px-2 py-0.5 text-[11px] font-medium text-blue-700 hover:bg-blue-100 disabled:opacity-50"
                    >
                      <RefreshCw
                        className={`h-3 w-3 ${
                          recheckingBlockId === activeEditorBlock.block_id ? "animate-spin" : ""
                        }`}
                      />
                      重新检验该段
                    </button>
                  )}
                  <button
                    type="button"
                    aria-label="关闭原位编辑框"
                    onClick={() => {
                      setEditor(null);
                      setEditorError(null);
                    }}
                    className="rounded p-0.5 text-slate-400 hover:bg-slate-100 hover:text-slate-600"
                  >
                    <X className="h-3.5 w-3.5" />
                  </button>
                </div>
              </div>

              {activeEditorBlock.protected_spans.length > 0 && (
                <div className="mb-2 flex items-start gap-1.5 rounded-md border border-amber-200 bg-amber-50 px-2.5 py-1.5 text-xs text-amber-800">
                  <ShieldAlert className="mt-0.5 h-3.5 w-3.5 shrink-0 text-amber-600" />
                  <span>
                    该段落包含 {activeEditorBlock.protected_spans.length}{" "}
                    处 Word 域代码保护区（如题注编号或交叉引用），请勿改动域内容；若确需调整建议改用批注导出。
                  </span>
                </div>
              )}

              <textarea
                aria-label="编辑段落正文"
                value={draftText}
                onChange={(e) => setDraftText(e.target.value)}
                onKeyDown={(e) => {
                  if ((e.metaKey || e.ctrlKey) && e.key === "Enter") {
                    e.preventDefault();
                    void handleSaveInlineEdit();
                  } else if (e.key === "Escape") {
                    e.preventDefault();
                    setEditor(null);
                    setEditorError(null);
                  }
                }}
                rows={Math.max(2, Math.min(8, Math.ceil(draftText.length / 40)))}
                autoFocus
                className="w-full resize-y rounded-md border border-slate-300 bg-white px-3 py-2 text-sm leading-6 text-slate-900 focus:border-blue-500 focus:outline-none"
              />

              {editorError && (
                <div className="mt-2 flex items-start gap-1.5 rounded-md border border-rose-200 bg-rose-50 px-2.5 py-1.5 text-xs text-rose-800">
                  <ShieldAlert className="mt-0.5 h-3.5 w-3.5 shrink-0 text-rose-600" />
                  <span>{editorError}</span>
                </div>
              )}

              <div className="mt-2.5 flex items-center justify-between gap-2">
                <span className="text-[11px] text-slate-500">Ctrl + Enter 保存，Esc 取消</span>
                <div className="flex items-center gap-2">
                  <button
                    type="button"
                    disabled={busyBlockId === activeEditorBlock.block_id}
                    onClick={() => {
                      setEditor(null);
                      setEditorError(null);
                    }}
                    className="rounded-md border border-slate-200 bg-white px-2.5 py-1 text-xs font-medium text-slate-600 hover:bg-slate-50"
                  >
                    取消
                  </button>
                  <button
                    type="button"
                    disabled={busyBlockId === activeEditorBlock.block_id}
                    onClick={() => void handleSaveInlineEdit()}
                    className="inline-flex items-center gap-1 rounded-md bg-blue-600 px-3 py-1 text-xs font-medium text-white hover:bg-blue-700 disabled:opacity-50"
                  >
                    <Check className="h-3.5 w-3.5" />
                    {busyBlockId === activeEditorBlock.block_id ? "保存中..." : "保存修改"}
                  </button>
                </div>
              </div>
            </div>
          )}

          {/* Floating read-only notice when double-clicking a protected/read-only paragraph */}
          {blockNotice && (
            <div
              onClick={(e) => e.stopPropagation()}
              style={{
                top: `${blockNotice.anchor.top}px`,
                left: `${blockNotice.anchor.left}px`,
                width: `${EDITOR_WIDTH_PX}px`,
              }}
              className="absolute z-30 flex max-w-[calc(100%-24px)] items-start justify-between gap-2 rounded-lg border border-amber-200 bg-amber-50/95 px-3 py-2 text-xs text-amber-900 shadow-lg"
            >
              <div className="flex items-start gap-1.5">
                <ShieldAlert className="mt-0.5 h-3.5 w-3.5 shrink-0 text-amber-600" />
                <span>{blockNotice.message}</span>
              </div>
              <button
                type="button"
                aria-label="关闭提示"
                onClick={() => setBlockNotice(null)}
                className="rounded p-0.5 text-amber-600 hover:bg-amber-100"
              >
                <X className="h-3.5 w-3.5" />
              </button>
            </div>
          )}
        </div>
      </div>
    </section>
  );
}
