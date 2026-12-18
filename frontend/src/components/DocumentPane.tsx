import {
  AlertTriangle,
  AlignLeft,
  BookOpen,
  BookmarkPlus,
  Check,
  Edit3,
  EyeOff,
  FileText,
  ImageOff,
  Layers,
  Loader2,
  Lock,
  MessageSquare,
  Printer,
  RefreshCw,
  ShieldAlert,
  X,
  ZoomIn,
} from "lucide-react";
import {
  Fragment,
  Suspense,
  lazy,
  useEffect,
  useMemo,
  useState,
  type MutableRefObject,
} from "react";
import { getMediaUrl } from "../api/client";
import type {
  BlockAlignment,
  BlockImageMeta,
  DocumentBlock,
  DocumentViewMode,
  FileFormat,
  ReviewIssue,
  RuntimeStatus,
  SessionDetail,
  TableContainer,
} from "../api/types";
import { classifyIssueTone, segmentTextWithIssues, type HighlightTone } from "../utils/highlight";

const LazyDocxOriginalPane = lazy(() =>
  import("./DocxOriginalPane").then((m) => ({ default: m.DocxOriginalPane }))
);
const LazyPdfPreviewPane = lazy(() =>
  import("./PdfPreviewPane").then((m) => ({ default: m.PdfPreviewPane }))
);

export interface DocumentPaneProps {
  session: SessionDetail;
  runtimeStatus?: RuntimeStatus;
  viewMode?: DocumentViewMode;
  onViewModeChange?: (mode: DocumentViewMode) => void;
  selectedIssueId: string | null;
  pulsingBlockId: string | null;
  blockRefs: MutableRefObject<Record<string, HTMLElement | null>>;
  isReviewing: boolean;
  busyIssueId: string | null;
  recheckingBlockId: string | null;
  savingBlockId: string | null;
  onSelectIssue: (issue: ReviewIssue) => void;
  onAcceptIssue: (issue: ReviewIssue) => Promise<boolean>;
  onIgnoreIssue: (issue: ReviewIssue) => Promise<boolean>;
  onWhitelistIssue: (issue: ReviewIssue) => Promise<boolean>;
  onEditBlock: (blockId: string, newText: string) => Promise<string | null>;
  onRecheckBlock: (blockId: string) => Promise<void> | void;
}

interface PopoverState {
  blockId: string;
  issueIds: string[];
}

interface LightboxImageState {
  url: string;
  mediaName: string;
  widthPt?: number | null;
  heightPt?: number | null;
}

interface ParsedVisualMeta {
  images: BlockImageMeta[];
  hasDrawing: boolean;
  drawingTextPreview: string;
  alignment: BlockAlignment | null;
  isCaptionStyle: boolean;
  isToc: boolean;
}

const TONE_CLASS_MAP: Record<HighlightTone, string> = {
  lexicon: "issue-underline issue-underline-lexicon",
  hard_rule: "issue-underline issue-underline-hard-rule",
  concept: "issue-underline issue-underline-concept",
};

const SOURCE_LABELS: Record<ReviewIssue["source"], string> = {
  lexicon: "本地词库",
  hard_rule: "硬规范",
  llm: "大模型",
  hybrid: "综合校验",
};

export function getDefaultViewMode(fileFormat: FileFormat): DocumentViewMode {
  return fileFormat === "docx" ? "original" : "simplified";
}

export function normalizeViewMode(
  mode: DocumentViewMode,
  fileFormat: FileFormat,
  libreofficeAvailable: boolean
): DocumentViewMode {
  if (fileFormat === "docx") {
    if (mode === "pdf" && !libreofficeAvailable) {
      return "original";
    }
    return mode;
  }
  if (fileFormat === "pdf") {
    return mode === "pdf" ? "pdf" : "simplified";
  }
  return "simplified";
}

function parseBlockVisualMeta(sourceMeta: Record<string, unknown> | undefined): ParsedVisualMeta {
  if (!sourceMeta || typeof sourceMeta !== "object") {
    return {
      images: [],
      hasDrawing: false,
      drawingTextPreview: "",
      alignment: null,
      isCaptionStyle: false,
      isToc: false,
    };
  }

  const images: BlockImageMeta[] = [];
  if (Array.isArray(sourceMeta.images)) {
    for (const raw of sourceMeta.images) {
      if (!raw || typeof raw !== "object") {
        continue;
      }
      const item = raw as Record<string, unknown>;
      const mediaName = typeof item.media_name === "string" ? item.media_name.trim() : "";
      if (!mediaName) {
        continue;
      }
      images.push({
        media_name: mediaName,
        rel_id: typeof item.rel_id === "string" ? item.rel_id : undefined,
        content_type: typeof item.content_type === "string" ? item.content_type : undefined,
        renderable: item.renderable === true,
        width_pt: typeof item.width_pt === "number" && Number.isFinite(item.width_pt) ? item.width_pt : null,
        height_pt:
          typeof item.height_pt === "number" && Number.isFinite(item.height_pt) ? item.height_pt : null,
        source_kind: typeof item.source_kind === "string" ? item.source_kind : undefined,
      });
    }
  }

  const rawAlign = typeof sourceMeta.alignment === "string" ? sourceMeta.alignment.toLowerCase() : "";
  const alignment: BlockAlignment | null =
    rawAlign === "left" || rawAlign === "center" || rawAlign === "right" || rawAlign === "both"
      ? rawAlign
      : null;

  return {
    images,
    hasDrawing: sourceMeta.has_drawing === true,
    drawingTextPreview:
      typeof sourceMeta.drawing_text_preview === "string"
        ? sourceMeta.drawing_text_preview.trim()
        : "",
    alignment,
    isCaptionStyle: sourceMeta.is_caption_style === true,
    isToc: sourceMeta.is_toc === true,
  };
}

function getAlignmentTextClass(alignment: BlockAlignment | null): string {
  switch (alignment) {
    case "center":
      return "text-center";
    case "right":
      return "text-right";
    case "both":
      return "text-justify";
    case "left":
      return "text-left";
    default:
      return "";
  }
}

function getAlignmentFlexClass(alignment: BlockAlignment | null): string {
  switch (alignment) {
    case "center":
      return "items-center";
    case "right":
      return "items-end";
    default:
      return "items-start";
  }
}

function formatMediaExtension(mediaName: string, contentType?: string): string {
  const dotIdx = mediaName.lastIndexOf(".");
  if (dotIdx >= 0 && dotIdx < mediaName.length - 1) {
    return mediaName.slice(dotIdx + 1).toUpperCase();
  }
  if (contentType && contentType.includes("/")) {
    return contentType.split("/")[1].replace(/^x-/, "").toUpperCase();
  }
  return "MEDIA";
}

function formatDimensionsPt(widthPt?: number | null, heightPt?: number | null): string | null {
  if (widthPt && heightPt) {
    return `${Math.round(widthPt)} × ${Math.round(heightPt)} pt`;
  }
  if (widthPt) {
    return `宽 ${Math.round(widthPt)} pt`;
  }
  if (heightPt) {
    return `高 ${Math.round(heightPt)} pt`;
  }
  return null;
}

function getHeadingClass(level: number | null): string {
  switch (level) {
    case 1:
      return "text-xl font-bold text-slate-900 tracking-tight mt-5 mb-2";
    case 2:
      return "text-lg font-semibold text-slate-900 mt-4 mb-1.5";
    case 3:
      return "text-base font-semibold text-slate-800 mt-3 mb-1";
    default:
      return "text-[15px] font-semibold text-slate-800 mt-2.5 mb-1";
  }
}

export function DocumentPane({
  session,
  runtimeStatus,
  viewMode: controlledViewMode,
  onViewModeChange,
  selectedIssueId,
  pulsingBlockId,
  blockRefs,
  isReviewing,
  busyIssueId,
  recheckingBlockId,
  savingBlockId,
  onSelectIssue,
  onAcceptIssue,
  onIgnoreIssue,
  onWhitelistIssue,
  onEditBlock,
  onRecheckBlock,
}: DocumentPaneProps) {
  const [internalViewMode, setInternalViewMode] = useState<DocumentViewMode>(() =>
    getDefaultViewMode(session.file_format)
  );
  const [popover, setPopover] = useState<PopoverState | null>(null);
  const [editingBlockId, setEditingBlockId] = useState<string | null>(null);
  const [draftText, setDraftText] = useState("");
  const [blockNotice, setBlockNotice] = useState<{ blockId: string; message: string } | null>(
    null
  );
  const [lightboxImage, setLightboxImage] = useState<LightboxImageState | null>(null);
  const [failedImages, setFailedImages] = useState<Record<string, boolean>>({});

  const libreofficeAvailable = Boolean(runtimeStatus?.libreoffice_available);
  const effectiveViewMode = normalizeViewMode(
    controlledViewMode ?? internalViewMode,
    session.file_format,
    libreofficeAvailable
  );

  const handleViewModeChange = (nextMode: DocumentViewMode) => {
    const normalized = normalizeViewMode(nextMode, session.file_format, libreofficeAvailable);
    if (onViewModeChange) {
      onViewModeChange(normalized);
    } else {
      setInternalViewMode(normalized);
    }
  };

  // Reset inline UI state & uncontrolled default view mode when switching sessions
  useEffect(() => {
    setInternalViewMode(getDefaultViewMode(session.file_format));
    setPopover(null);
    setEditingBlockId(null);
    setDraftText("");
    setBlockNotice(null);
    setLightboxImage(null);
    setFailedImages({});
  }, [session.id, session.file_format]);

  // Cancel any open inline editor when streaming review starts
  useEffect(() => {
    if (isReviewing) {
      setEditingBlockId(null);
    }
  }, [isReviewing]);

  // Close simplified-view overlays when leaving simplified mode
  useEffect(() => {
    if (effectiveViewMode !== "simplified") {
      setEditingBlockId(null);
      setPopover(null);
      setBlockNotice(null);
      setLightboxImage(null);
    }
  }, [effectiveViewMode]);

  // Close lightbox or popover on Escape
  useEffect(() => {
    if (!popover && !lightboxImage) {
      return;
    }
    const handleKeyDown = (e: KeyboardEvent) => {
      if (e.key === "Escape") {
        if (lightboxImage) {
          setLightboxImage(null);
        } else if (popover) {
          setPopover(null);
        }
      }
    };
    document.addEventListener("keydown", handleKeyDown);
    return () => document.removeEventListener("keydown", handleKeyDown);
  }, [popover, lightboxImage]);

  const sortedBlocks = useMemo(
    () => [...session.blocks].sort((a, b) => a.order_index - b.order_index),
    [session.blocks]
  );

  const blocksById = useMemo(() => {
    const map: Record<string, DocumentBlock> = {};
    for (const blk of session.blocks) {
      map[blk.block_id] = blk;
    }
    return map;
  }, [session.blocks]);

  const tablesByIdx = useMemo(() => {
    const map = new Map<number, TableContainer>();
    for (const tbl of session.tables) {
      map.set(tbl.table_idx, tbl);
    }
    return map;
  }, [session.tables]);

  const issuesByBlock = useMemo(() => {
    const map: Record<string, ReviewIssue[]> = {};
    for (const iss of session.issues) {
      if (!map[iss.block_id]) {
        map[iss.block_id] = [];
      }
      map[iss.block_id].push(iss);
    }
    return map;
  }, [session.issues]);

  const totalChars = useMemo(
    () => session.blocks.reduce((sum, blk) => sum + blk.text.length, 0),
    [session.blocks]
  );

  const selectedIssuePage = useMemo(() => {
    if (!selectedIssueId) {
      return undefined;
    }
    const issue = session.issues.find((i) => i.issue_id === selectedIssueId);
    if (!issue) {
      return undefined;
    }
    const blk = blocksById[issue.block_id];
    return blk?.page_number ?? undefined;
  }, [selectedIssueId, session.issues, blocksById]);

  const handleStartEdit = (block: DocumentBlock) => {
    if (isReviewing) {
      return;
    }
    setPopover(null);
    if (!block.editable) {
      const visual = parseBlockVisualMeta(block.source_meta);
      const isPureVisual =
        (visual.images.length > 0 || visual.hasDrawing) && block.text.trim() === "";
      setBlockNotice({
        blockId: block.block_id,
        message:
          block.block_type === "pdf_page_block"
            ? "PDF 段落为只读审校模式，不支持原位编辑，请导出审校意见汇总表。"
            : isPureVisual
              ? "该段落为纯图片或图表占位，不支持文本原位编辑。"
              : "该段落为只读状态（含未合并的 Word 修订痕迹），不支持直接改写，请仅定位查看或导出批注/意见表。",
      });
      return;
    }
    setBlockNotice(null);
    setEditingBlockId(block.block_id);
    setDraftText(block.text);
  };

  const handleSaveEdit = async (block: DocumentBlock) => {
    if (isReviewing) {
      return;
    }
    const err = await onEditBlock(block.block_id, draftText);
    if (err) {
      setBlockNotice({
        blockId: block.block_id,
        message: err,
      });
      return;
    }
    setEditingBlockId(null);
    setBlockNotice(null);
  };

  const handleCancelEdit = () => {
    setEditingBlockId(null);
    setDraftText("");
    setBlockNotice(null);
  };

  const renderBlockVisuals = (
    block: DocumentBlock,
    visual: ParsedVisualMeta,
    compact: boolean
  ) => {
    if (visual.images.length === 0 && !visual.hasDrawing) {
      return null;
    }
    const flexAlign = getAlignmentFlexClass(visual.alignment);
    return (
      <div
        className={`flex flex-col gap-2 ${flexAlign} ${block.text.length > 0 ? "mt-2" : "my-1"}`}
        onDoubleClick={(e) => e.stopPropagation()}
      >
        {visual.images.map((img, idx) => {
          const mediaUrl = getMediaUrl(session.id, img.media_name);
          const failureKey = `${block.block_id}:${idx}:${img.media_name}`;
          const dimLabel = formatDimensionsPt(img.width_pt, img.height_pt);
          const extLabel = formatMediaExtension(img.media_name, img.content_type);

          if (img.renderable && !failedImages[failureKey]) {
            const widthPx =
              img.width_pt && img.width_pt > 0 ? Math.round(img.width_pt * (96 / 72)) : undefined;
            return (
              <div
                key={`${img.media_name}-${idx}`}
                className="group/img relative inline-flex max-w-full flex-col"
              >
                <button
                  type="button"
                  aria-label={`放大查看图片 ${img.media_name}`}
                  onClick={(e) => {
                    e.stopPropagation();
                    setLightboxImage({
                      url: mediaUrl,
                      mediaName: img.media_name,
                      widthPt: img.width_pt,
                      heightPt: img.height_pt,
                    });
                  }}
                  className="relative inline-flex max-w-full cursor-zoom-in overflow-hidden rounded-lg border border-slate-200 bg-slate-50/70 p-1 transition hover:border-blue-300 hover:shadow-xs focus:ring-2 focus:ring-blue-500/40 focus:outline-none"
                >
                  <img
                    src={mediaUrl}
                    alt={img.media_name}
                    loading="lazy"
                    onError={() =>
                      setFailedImages((prev) => ({
                        ...prev,
                        [failureKey]: true,
                      }))
                    }
                    style={
                      widthPx
                        ? { width: `${Math.min(widthPx, compact ? 280 : 680)}px`, maxWidth: "100%" }
                        : undefined
                    }
                    className={`h-auto max-w-full rounded object-contain ${
                      compact ? "max-h-[200px]" : "max-h-[420px]"
                    }`}
                  />
                  <span className="pointer-events-none absolute right-2 bottom-2 inline-flex items-center gap-1 rounded-md bg-slate-900/70 px-1.5 py-0.5 text-[10px] font-medium text-white opacity-0 transition group-hover/img:opacity-100">
                    <ZoomIn className="h-3 w-3" />
                    查看大图
                  </span>
                </button>
                {!compact && dimLabel && (
                  <span className="mt-0.5 text-[10px] text-slate-400">
                    {img.media_name} · {dimLabel}
                  </span>
                )}
              </div>
            );
          }

          return (
            <div
              key={`${img.media_name}-${idx}`}
              data-testid={`non-renderable-media-${block.block_id}-${idx}`}
              className={`w-full max-w-lg rounded-lg border border-dashed border-slate-300 bg-slate-50/90 ${
                compact ? "px-2.5 py-2" : "px-3.5 py-2.5"
              } text-left text-xs text-slate-600`}
            >
              <div className="flex items-start gap-2.5">
                <ImageOff className="mt-0.5 h-4 w-4 shrink-0 text-slate-400" />
                <div className="min-w-0 flex-1 space-y-1">
                  <div className="flex flex-wrap items-center gap-1.5">
                    <span className="rounded bg-slate-200/80 px-1.5 py-0.5 font-mono text-[10px] font-semibold text-slate-700">
                      {extLabel}
                    </span>
                    <span className="truncate font-medium text-slate-800">{img.media_name}</span>
                    {dimLabel && (
                      <span className="text-[10px] text-slate-400">{dimLabel}</span>
                    )}
                  </div>
                  <p className="text-[11px] leading-4 text-slate-500">
                    {img.renderable
                      ? "图片资源加载失败，可在原版纸面或导出的 Word 文档中核对原图。"
                      : libreofficeAvailable
                        ? "非 Web 图片格式（矢量/元文件），浏览器无法直接显示；可切换至「1:1 打印版 (PDF)」或在 Word 中查看原图。"
                        : "非 Web 图片格式（矢量/元文件），浏览器无法直接显示；可在 Word 中查看原图（安装 LibreOffice 后支持 1:1 PDF 预览）。"}
                  </p>
                </div>
              </div>
            </div>
          );
        })}

        {visual.hasDrawing && (
          <div
            data-testid={`drawing-placeholder-${block.block_id}`}
            className={`w-full max-w-lg rounded-lg border border-dashed border-indigo-200 bg-indigo-50/40 ${
              compact ? "px-2.5 py-2" : "px-3.5 py-2.5"
            } text-left text-xs text-slate-700`}
          >
            <div className="flex items-start gap-2.5">
              <Layers className="mt-0.5 h-4 w-4 shrink-0 text-indigo-500" />
              <div className="min-w-0 flex-1 space-y-1">
                <div className="flex flex-wrap items-center gap-1.5">
                  <span className="font-medium text-slate-800">
                    Word 矢量图形 / 文本框 / 图表
                  </span>
                  {session.file_format === "docx" && (
                    <span className="rounded bg-indigo-100/80 px-1.5 py-0.5 text-[10px] font-medium text-indigo-700">
                      可在上方「原版纸面」查看完整布局
                    </span>
                  )}
                </div>
                {visual.drawingTextPreview ? (
                  <p className="rounded bg-white/80 px-2 py-1 text-[11px] leading-5 text-slate-600 ring-1 ring-indigo-100">
                    图形内文本预览：{visual.drawingTextPreview}
                  </p>
                ) : (
                  <p className="text-[11px] leading-4 text-slate-500">
                    该段落包含内嵌矢量图形或自选形状，精简视图以占位卡展示以保留阅读顺序。
                  </p>
                )}
              </div>
            </div>
          </div>
        )}
      </div>
    );
  };

  const renderBlockContent = (block: DocumentBlock, compact = false) => {
    const blockIssues = issuesByBlock[block.block_id] ?? [];
    const pendingParagraphIssues = blockIssues.filter(
      (i) => i.status === "pending" && i.is_paragraph_level
    );
    const hasSuperseded = blockIssues.some((i) => i.status === "superseded");
    const isEditing = editingBlockId === block.block_id;
    const isPulsing = pulsingBlockId === block.block_id;
    const isRechecking = recheckingBlockId === block.block_id;
    const isSaving = savingBlockId === block.block_id;
    const hasProtectedSpans = block.protected_spans.length > 0;

    const visual = parseBlockVisualMeta(block.source_meta);
    const hasVisual = visual.images.length > 0 || visual.hasDrawing;
    const alignmentClass = getAlignmentTextClass(visual.alignment);

    const segments = segmentTextWithIssues(block.text, blockIssues);

    const activePopoverIssues =
      popover && popover.blockId === block.block_id
        ? blockIssues.filter(
            (iss) => popover.issueIds.includes(iss.issue_id) && iss.status === "pending"
          )
        : [];

    const isHeading = block.block_type === "heading";
    const textClass = isHeading
      ? getHeadingClass(block.heading_level)
      : visual.isCaptionStyle
        ? "text-[13.5px] leading-6 font-medium text-slate-600"
        : compact
          ? "text-[13.5px] leading-6 text-slate-800"
          : "text-[15px] leading-8 text-slate-800";

    const showTextRow = segments.length > 0 || Boolean(block.auto_number_prefix) || !hasVisual;

    return (
      <div
        key={block.block_id}
        data-testid={`doc-block-${block.block_id}`}
        ref={(el) => {
          blockRefs.current[block.block_id] = el;
        }}
        onDoubleClick={(e) => {
          e.stopPropagation();
          if (!isEditing && !isReviewing) {
            handleStartEdit(block);
          }
        }}
        className={`group relative rounded-md transition-colors ${
          compact ? "px-1.5 py-1" : "px-3 py-1.5"
        } ${isPulsing ? "block-pulse" : ""} ${
          !isEditing && !isReviewing && block.editable ? "hover:bg-slate-50/80" : ""
        }`}
      >
        {isEditing ? (
          <div
            className="rounded-lg border border-blue-300 bg-blue-50/30 p-3 shadow-xs"
            onDoubleClick={(e) => e.stopPropagation()}
          >
            {hasProtectedSpans && (
              <div className="mb-2 flex items-start gap-1.5 rounded-md border border-amber-200 bg-amber-50 px-2.5 py-1.5 text-xs text-amber-800">
                <ShieldAlert className="mt-0.5 h-3.5 w-3.5 shrink-0 text-amber-600" />
                <span>
                  该段落包含 {block.protected_spans.length} 处 Word 域代码保护区（如题注编号或交叉引用），请勿改动域内容；若确需调整建议改用批注导出。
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
                  void handleSaveEdit(block);
                } else if (e.key === "Escape") {
                  e.preventDefault();
                  handleCancelEdit();
                }
              }}
              rows={Math.max(2, Math.min(8, Math.ceil(draftText.length / 45)))}
              autoFocus
              className="w-full resize-y rounded-md border border-slate-300 bg-white px-3 py-2 text-sm leading-7 text-slate-900 focus:border-blue-500 focus:outline-none"
            />
            <div className="mt-2 flex items-center justify-between gap-2">
              <span className="text-[11px] text-slate-500">
                Ctrl + Enter 保存，Esc 取消
              </span>
              <div className="flex items-center gap-2">
                <button
                  type="button"
                  onClick={handleCancelEdit}
                  disabled={isSaving}
                  className="rounded-md border border-slate-200 bg-white px-2.5 py-1 text-xs font-medium text-slate-600 hover:bg-slate-50"
                >
                  取消
                </button>
                <button
                  type="button"
                  onClick={() => void handleSaveEdit(block)}
                  disabled={isSaving}
                  className="inline-flex items-center gap-1 rounded-md bg-blue-600 px-3 py-1 text-xs font-medium text-white hover:bg-blue-700 disabled:opacity-50"
                >
                  <Check className="h-3.5 w-3.5" />
                  {isSaving ? "保存中..." : "保存修改"}
                </button>
              </div>
            </div>
          </div>
        ) : (
          <>
            {showTextRow && (
              <div
                className={`relative ${textClass} ${alignmentClass} whitespace-pre-wrap break-words`}
              >
                {block.auto_number_prefix && (
                  <span
                    className="mr-2 inline-block select-none rounded bg-slate-100 px-1.5 py-0.5 font-mono text-[0.82em] font-medium text-slate-500"
                    title="Word 自动编号（只读）"
                  >
                    {block.auto_number_prefix}
                  </span>
                )}

                {segments.length === 0 ? (
                  !hasVisual ? (
                    <span className="text-slate-300">（空段落）</span>
                  ) : null
                ) : (
                  segments.map((seg) => {
                    if (seg.issues.length === 0 || !seg.primaryTone) {
                      return <Fragment key={`${seg.start}-${seg.end}`}>{seg.text}</Fragment>;
                    }

                    const primaryIssue = seg.issues[0];
                    const isActive = seg.issues.some((iss) => iss.issue_id === selectedIssueId);
                    const overlapClass = seg.issues.length > 1 ? "issue-underline-overlap" : "";

                    return (
                      <span
                        key={`${seg.start}-${seg.end}`}
                        role="button"
                        tabIndex={0}
                        data-testid={`highlight-span-${block.block_id}-${primaryIssue.issue_id}`}
                        data-active={isActive ? "true" : "false"}
                        title={`${SOURCE_LABELS[primaryIssue.source]}：${primaryIssue.reason || primaryIssue.suggested_text || "点击处理"}`}
                        onClick={(e) => {
                          e.stopPropagation();
                          onSelectIssue(primaryIssue);
                          setPopover({
                            blockId: block.block_id,
                            issueIds: seg.issues.map((i) => i.issue_id),
                          });
                        }}
                        onKeyDown={(e) => {
                          if (e.key === "Enter" || e.key === " ") {
                            e.preventDefault();
                            e.stopPropagation();
                            onSelectIssue(primaryIssue);
                            setPopover({
                              blockId: block.block_id,
                              issueIds: seg.issues.map((i) => i.issue_id),
                            });
                          }
                        }}
                        className={`${TONE_CLASS_MAP[seg.primaryTone]} ${overlapClass}`}
                      >
                        {seg.text}
                      </span>
                    );
                  })
                )}

                {/* Subtle hover indicator for editability / protection */}
                {!compact && (
                  <span className="ml-2 inline-flex align-middle opacity-0 transition-opacity group-hover:opacity-100">
                    {!block.editable ? (
                      <span
                        className="inline-flex items-center gap-0.5 rounded bg-slate-100 px-1.5 py-0.5 text-[10px] font-normal text-slate-500"
                        title="只读段落"
                      >
                        <Lock className="h-2.5 w-2.5" />
                        只读
                      </span>
                    ) : (
                      <button
                        type="button"
                        disabled={isReviewing}
                        onClick={(e) => {
                          e.stopPropagation();
                          handleStartEdit(block);
                        }}
                        title={
                          isReviewing ? "审校进行中，暂不可编辑" : "双击段落或点击此处进入原位微调"
                        }
                        className="inline-flex items-center gap-0.5 rounded bg-slate-100 px-1.5 py-0.5 text-[10px] font-normal text-slate-500 hover:bg-blue-50 hover:text-blue-700 disabled:cursor-not-allowed disabled:opacity-45"
                      >
                        <Edit3 className="h-2.5 w-2.5" />
                        微调
                      </button>
                    )}
                  </span>
                )}
              </div>
            )}

            {renderBlockVisuals(block, visual, compact)}
          </>
        )}

        {/* Quick-action popover for clicked inline underline */}
        {activePopoverIssues.length > 0 && (
          <div
            data-testid="quick-action-popover"
            onClick={(e) => e.stopPropagation()}
            onDoubleClick={(e) => e.stopPropagation()}
            className="mt-2 rounded-xl border border-slate-200 bg-white p-3 shadow-lg ring-1 ring-slate-900/5"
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
                  block.editable && !iss.is_paragraph_level && Boolean(iss.suggested_text);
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
                            const ok = await onAcceptIssue(iss);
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
                          const ok = await onIgnoreIssue(iss);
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
                            const ok = await onWhitelistIssue(iss);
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

        {/* Gentle read-only or protected-span edit notice */}
        {blockNotice && blockNotice.blockId === block.block_id && (
          <div className="mt-1.5 flex items-start justify-between gap-2 rounded-lg border border-amber-200 bg-amber-50/90 px-3 py-2 text-xs text-amber-900">
            <div className="flex items-start gap-1.5">
              <ShieldAlert className="mt-0.5 h-3.5 w-3.5 shrink-0 text-amber-600" />
              <span>{blockNotice.message}</span>
            </div>
            <button
              type="button"
              onClick={() => setBlockNotice(null)}
              aria-label="关闭提示"
              className="rounded p-0.5 text-amber-600 hover:bg-amber-100"
            >
              <X className="h-3.5 w-3.5" />
            </button>
          </div>
        )}

        {/* Paragraph-level advisory issues chip */}
        {pendingParagraphIssues.length > 0 && (
          <div className="mt-1 flex flex-wrap items-center gap-1.5">
            {pendingParagraphIssues.map((iss) => (
              <button
                key={iss.issue_id}
                type="button"
                onClick={(e) => {
                  e.stopPropagation();
                  onSelectIssue(iss);
                }}
                className={`inline-flex items-center gap-1 rounded-full border px-2 py-0.5 text-[11px] font-medium transition ${
                  selectedIssueId === iss.issue_id
                    ? "border-violet-400 bg-violet-100 text-violet-800"
                    : "border-violet-200 bg-violet-50/80 text-violet-700 hover:bg-violet-100"
                }`}
              >
                <MessageSquare className="h-3 w-3" />
                段落级意见：{iss.reason.slice(0, 28)}
                {iss.reason.length > 28 ? "…" : ""}
              </button>
            ))}
          </div>
        )}

        {/* Superseded issues recheck bar */}
        {hasSuperseded && !isEditing && (
          <div className="mt-1.5 flex items-center justify-between gap-2 rounded-md border border-slate-200 bg-slate-50 px-2.5 py-1 text-xs text-slate-600">
            <span>该段已手动编辑，部分旧问题已标记失效</span>
            <button
              type="button"
              disabled={isRechecking || isReviewing}
              onClick={(e) => {
                e.stopPropagation();
                void onRecheckBlock(block.block_id);
              }}
              className="inline-flex items-center gap-1 rounded-md border border-blue-200 bg-white px-2 py-0.5 text-xs font-medium text-blue-700 hover:bg-blue-50 disabled:cursor-not-allowed disabled:opacity-50"
            >
              <RefreshCw className={`h-3 w-3 ${isRechecking ? "animate-spin" : ""}`} />
              重新检验该段
            </button>
          </div>
        )}
      </div>
    );
  };

  const renderTable = (table: TableContainer) => {
    const rowsMap = new Map<number, TableContainer["cells"]>();
    for (const cell of table.cells) {
      const existing = rowsMap.get(cell.row_idx) ?? [];
      existing.push(cell);
      rowsMap.set(cell.row_idx, existing);
    }
    const rowIndices = Array.from(rowsMap.keys()).sort((a, b) => a - b);

    return (
      <div
        key={`table-${table.table_idx}`}
        className="my-4 overflow-x-auto rounded-lg border border-slate-200"
      >
        <table className="w-full border-collapse text-left">
          <tbody>
            {rowIndices.map((rIdx) => {
              const cells = [...(rowsMap.get(rIdx) ?? [])].sort((a, b) => a.col_idx - b.col_idx);
              const isHeaderRow = rIdx === 0;
              return (
                <tr key={rIdx} className={isHeaderRow ? "bg-slate-50/90" : "bg-white"}>
                  {cells.map((cell) => (
                    <td
                      key={`${cell.row_idx}-${cell.col_idx}`}
                      rowSpan={cell.row_span > 1 ? cell.row_span : undefined}
                      colSpan={cell.col_span > 1 ? cell.col_span : undefined}
                      className={`border border-slate-200 align-top ${
                        isHeaderRow ? "font-medium" : ""
                      } p-1.5`}
                    >
                      {cell.block_ids.length === 0 ? (
                        <span className="px-1 text-xs text-slate-300">—</span>
                      ) : (
                        <div className="space-y-0.5">
                          {cell.block_ids.map((bid) => {
                            const blk = blocksById[bid];
                            return blk ? renderBlockContent(blk, true) : null;
                          })}
                        </div>
                      )}
                    </td>
                  ))}
                </tr>
              );
            })}
          </tbody>
        </table>
      </div>
    );
  };

  const viewOptions = useMemo(() => {
    const opts: Array<{
      mode: DocumentViewMode;
      label: string;
      icon: typeof BookOpen;
      title: string;
    }> = [];
    if (session.file_format === "docx") {
      opts.push(
        {
          mode: "original",
          label: "原版纸面",
          icon: BookOpen,
          title: "高保真还原 Word 纸面排版、表格与插图，支持审校定位与原位微调",
        },
        {
          mode: "simplified",
          label: "精简审校",
          icon: AlignLeft,
          title: "轻量精简视图，清晰呈现文本、表格、内嵌图片与矢量占位",
        }
      );
      if (libreofficeAvailable) {
        opts.push({
          mode: "pdf",
          label: "1:1 打印版 (PDF)",
          icon: Printer,
          title: "使用本机 LibreOffice 生成 1:1 打印级分页 PDF 预览",
        });
      }
    } else if (session.file_format === "pdf") {
      opts.push(
        {
          mode: "simplified",
          label: "精简审校",
          icon: AlignLeft,
          title: "PDF 文本层高亮定位审校视图",
        },
        {
          mode: "pdf",
          label: "原版 PDF",
          icon: FileText,
          title: "使用内置 PDF.js 渲染原版 PDF 页面（无需 LibreOffice）",
        }
      );
    } else {
      opts.push({
        mode: "simplified",
        label: "精简审校",
        icon: AlignLeft,
        title: "文本/Markdown 精简审校视图",
      });
    }
    return opts;
  }, [session.file_format, libreofficeAvailable]);

  const renderedTables = new Set<number>();
  let lastPdfPage: number | null = null;

  return (
    <div className="flex min-h-0 flex-1 flex-col bg-[#f3f5f8]">
      {/* Document top bar + tri-mode view switcher */}
      <div className="flex shrink-0 flex-wrap items-center justify-between gap-2 border-b border-slate-200 bg-white px-4 py-2.5">
        <div className="min-w-0">
          <h1 className="truncate text-sm font-semibold text-slate-900">{session.title}</h1>
          <p className="mt-0.5 truncate text-[11px] text-slate-500">
            {session.filename} · {session.blocks.length} 个文本块 · {totalChars.toLocaleString()} 字
            {session.file_format === "pdf"
              ? " · PDF 只读审校"
              : " · 双击段落可原位微调"}
          </p>
        </div>

        <div
          role="group"
          aria-label="文档视图切换"
          className="inline-flex flex-wrap items-center gap-0.5 rounded-lg border border-slate-200 bg-slate-100/80 p-0.5"
        >
          {viewOptions.map((opt) => {
            const Icon = opt.icon;
            const active = effectiveViewMode === opt.mode;
            return (
              <button
                key={opt.mode}
                type="button"
                data-testid={`view-mode-${opt.mode}`}
                aria-pressed={active}
                title={opt.title}
                onClick={() => handleViewModeChange(opt.mode)}
                className={`inline-flex items-center gap-1.5 rounded-md px-2.5 py-1 text-xs font-medium transition ${
                  active
                    ? "bg-white text-blue-700 shadow-xs ring-1 ring-slate-200/80"
                    : "text-slate-600 hover:bg-white/60 hover:text-slate-900"
                }`}
              >
                <Icon className="h-3.5 w-3.5" />
                <span>{opt.label}</span>
              </button>
            );
          })}
        </div>
      </div>

      {/* Active Document View */}
      {effectiveViewMode === "original" && session.file_format === "docx" ? (
        <Suspense
          fallback={
            <section
              aria-label="原版纸面审校视图加载中"
              className="flex min-h-0 flex-1 flex-col items-center justify-center gap-2 bg-[#f3f5f8] text-sm text-slate-500"
            >
              <Loader2 className="h-6 w-6 animate-spin text-blue-600" />
              <span>正在加载 Word 原版纸面引擎...</span>
            </section>
          }
        >
          <LazyDocxOriginalPane
            sessionId={session.id}
            blocks={session.blocks}
            issues={session.issues}
            selectedIssueId={selectedIssueId}
            pulsingBlockId={pulsingBlockId}
            blockRefs={blockRefs}
            editCursor={session.edit_cursor}
            isReviewing={isReviewing}
            busyIssueId={busyIssueId}
            busyBlockId={savingBlockId}
            recheckingBlockId={recheckingBlockId}
            warnings={session.warnings}
            hasTrackedChanges={session.has_tracked_changes}
            onSelectIssue={onSelectIssue}
            onAcceptIssue={onAcceptIssue}
            onIgnoreIssue={onIgnoreIssue}
            onWhitelistIssue={onWhitelistIssue}
            onSaveBlockEdit={onEditBlock}
            onRecheckBlock={onRecheckBlock}
            onFallbackToSimplified={() => handleViewModeChange("simplified")}
          />
        </Suspense>
      ) : effectiveViewMode === "pdf" ? (
        <Suspense
          fallback={
            <section
              aria-label="PDF 预览引擎加载中"
              className="flex min-h-0 flex-1 flex-col items-center justify-center gap-2 bg-[#f3f5f8] text-sm text-slate-500"
            >
              <Loader2 className="h-6 w-6 animate-spin text-blue-600" />
              <span>正在加载 1:1 PDF 预览引擎...</span>
            </section>
          }
        >
          <LazyPdfPreviewPane
            sessionId={session.id}
            editCursor={session.edit_cursor}
            isNativePdf={session.file_format === "pdf"}
            initialPage={selectedIssuePage}
            onFallbackToSimplified={() => handleViewModeChange("simplified")}
            fallbackLabel="切换到精简审校"
          />
        </Suspense>
      ) : (
        <section
          aria-label="报告文档阅读区"
          className="workbench-scroll min-h-0 flex-1 overflow-y-auto bg-[#f3f5f8] px-4 py-5 sm:px-6"
        >
          <div className="mx-auto max-w-[820px]">
            {/* Warnings banner (tracked changes / PDF read-only notices) */}
            {(session.has_tracked_changes || session.warnings.length > 0) && (
              <div className="mb-4 rounded-xl border border-amber-200 bg-amber-50/90 px-4 py-3 text-xs text-amber-900 shadow-xs">
                <div className="flex items-start gap-2">
                  <AlertTriangle className="mt-0.5 h-4 w-4 shrink-0 text-amber-600" />
                  <div className="space-y-1">
                    {session.warnings.length > 0 ? (
                      session.warnings.map((w, idx) => <p key={idx}>{w}</p>)
                    ) : (
                      <p>检测到未合并的 Word 修订痕迹，含修订段落已自动锁定为只读保护模式。</p>
                    )}
                  </div>
                </div>
              </div>
            )}

            {/* Paper surface */}
            <article className="rounded-xl border border-slate-200/90 bg-white shadow-xs">
              {/* Compact legend header */}
              <header className="flex flex-wrap items-center justify-between gap-2 border-b border-slate-100 px-6 py-3">
                <span className="text-xs font-medium text-slate-500">精简审校视图</span>
                <div className="flex flex-wrap items-center gap-3 text-[11px] text-slate-500">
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
              </header>

              {/* Document body */}
              <div className="space-y-1 px-6 py-5 sm:px-8">
                {sortedBlocks.length === 0 ? (
                  <div className="py-12 text-center text-sm text-slate-400">
                    文档内容为空
                  </div>
                ) : (
                  sortedBlocks.map((block) => {
                    // Render structured tables in document reading order
                    if (block.block_type === "table_cell") {
                      const rawTblIdx = block.source_meta?.table_idx;
                      const tblIdx =
                        typeof rawTblIdx === "number"
                          ? rawTblIdx
                          : typeof rawTblIdx === "string" && rawTblIdx.trim() !== ""
                            ? Number(rawTblIdx)
                            : Number.NaN;
                      if (Number.isInteger(tblIdx) && tablesByIdx.has(tblIdx)) {
                        if (renderedTables.has(tblIdx)) {
                          return null;
                        }
                        renderedTables.add(tblIdx);
                        const table = tablesByIdx.get(tblIdx)!;
                        return renderTable(table);
                      }
                    }

                    // Render PDF page header divider whenever page number changes
                    if (block.block_type === "pdf_page_block" && block.page_number !== null) {
                      const showHeader = block.page_number !== lastPdfPage;
                      lastPdfPage = block.page_number;
                      return (
                        <Fragment key={block.block_id}>
                          {showHeader && (
                            <div className="mt-4 mb-2 flex items-center gap-2 border-b border-slate-100 pb-1 text-xs font-medium text-slate-400">
                              <span>第 {block.page_number} 页 · 只读</span>
                            </div>
                          )}
                          {renderBlockContent(block)}
                        </Fragment>
                      );
                    }

                    return renderBlockContent(block);
                  })
                )}
              </div>
            </article>
          </div>
        </section>
      )}

      {/* Click-to-zoom Image Lightbox Modal */}
      {lightboxImage && (
        <div
          role="dialog"
          aria-modal="true"
          aria-label="图片大图预览"
          data-testid="image-lightbox-modal"
          onClick={() => setLightboxImage(null)}
          className="fixed inset-0 z-50 flex items-center justify-center bg-slate-950/75 p-4 backdrop-blur-[1px]"
        >
          <div
            onClick={(e) => e.stopPropagation()}
            className="relative flex max-h-[90vh] max-w-[90vw] flex-col overflow-hidden rounded-xl border border-slate-700/60 bg-white shadow-2xl"
          >
            <div className="flex items-center justify-between gap-4 border-b border-slate-200 px-4 py-2.5 text-xs text-slate-600">
              <div className="flex min-w-0 items-center gap-2">
                <span className="truncate font-medium text-slate-900">
                  {lightboxImage.mediaName}
                </span>
                {formatDimensionsPt(lightboxImage.widthPt, lightboxImage.heightPt) && (
                  <span className="shrink-0 rounded bg-slate-100 px-1.5 py-0.5 font-mono text-[10px] text-slate-500">
                    {formatDimensionsPt(lightboxImage.widthPt, lightboxImage.heightPt)}
                  </span>
                )}
              </div>
              <button
                type="button"
                aria-label="关闭大图预览"
                onClick={() => setLightboxImage(null)}
                className="rounded-md p-1 text-slate-400 hover:bg-slate-100 hover:text-slate-700"
              >
                <X className="h-4 w-4" />
              </button>
            </div>
            <div className="workbench-scroll flex min-h-0 flex-1 items-center justify-center overflow-auto bg-slate-100/80 p-4">
              <img
                src={lightboxImage.url}
                alt={lightboxImage.mediaName}
                className="max-h-[78vh] max-w-[84vw] rounded object-contain shadow-sm"
              />
            </div>
          </div>
        </div>
      )}
    </div>
  );
}
