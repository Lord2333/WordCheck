import {
  ChevronLeft,
  ChevronRight,
  FileWarning,
  Loader2,
  RefreshCw,
  ZoomIn,
  ZoomOut,
} from "lucide-react";
import * as pdfjsLib from "pdfjs-dist";
import type { PDFDocumentLoadingTask, PDFDocumentProxy, RenderTask } from "pdfjs-dist/types/src/display/api";
import pdfWorkerUrl from "pdfjs-dist/build/pdf.worker.min.mjs?url";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { getPreviewPdfUrl } from "../api/client";

// Strictly bind PDF.js worker to the Vite-bundled local asset (zero public CDN requests)
pdfjsLib.GlobalWorkerOptions.workerSrc = pdfWorkerUrl;

export type PdfZoomMode = 0.75 | 1 | 1.25 | 1.5 | "fit";

export interface PdfPreviewPaneProps {
  sessionId: string;
  /** Current session edit cursor; when it advances beyond the loaded PDF snapshot, a refresh banner prompts the user. */
  editCursor?: number;
  /** Set true when the uploaded source document is already a native PDF (hides edit-stale LibreOffice refresh prompt). */
  isNativePdf?: boolean;
  /** Optional 1-based page number to scroll to after loading. */
  initialPage?: number;
  /** Optional fallback callback (e.g. switch back to simplified or original DOCX view when LibreOffice returns 503). */
  onFallbackToSimplified?: () => void;
  /** Optional label for the fallback button. */
  fallbackLabel?: string;
}

const DEFAULT_PDF_PAGE_WIDTH = 595; // Standard A4 width in PDF points
const DEFAULT_PDF_PAGE_HEIGHT = 842; // Standard A4 height in PDF points

const ZOOM_PRESETS: ReadonlyArray<{ value: PdfZoomMode; label: string }> = [
  { value: 0.75, label: "75%" },
  { value: 1, label: "100%" },
  { value: 1.25, label: "125%" },
  { value: 1.5, label: "150%" },
  { value: "fit", label: "适应宽度" },
];

const NUMERIC_ZOOMS: readonly number[] = [0.5, 0.75, 1, 1.25, 1.5, 2];

async function parsePdfError(response: Response): Promise<string> {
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
    // Fall back to HTTP status text below.
  }
  if (response.status === 503) {
    return "本机未安装 LibreOffice，暂无法将 Word 转换为 1:1 打印版 PDF，请继续使用原版纸面或精简审校视图。";
  }
  return response.statusText || `加载 PDF 预览失败 (HTTP ${response.status})`;
}

interface PdfPageCanvasProps {
  pdfDoc: PDFDocumentProxy;
  pageNumber: number;
  scale: number;
  estimatedWidth: number;
  estimatedHeight: number;
  registerPageEl: (pageNumber: number, el: HTMLDivElement | null) => void;
}

function PdfPageCanvas({
  pdfDoc,
  pageNumber,
  scale,
  estimatedWidth,
  estimatedHeight,
  registerPageEl,
}: PdfPageCanvasProps) {
  const containerRef = useRef<HTMLDivElement | null>(null);
  const canvasRef = useRef<HTMLCanvasElement | null>(null);
  const [shouldRender, setShouldRender] = useState(pageNumber <= 2);
  const [renderedSize, setRenderedSize] = useState<{ width: number; height: number } | null>(null);
  const [pageError, setPageError] = useState<string | null>(null);

  const setCombinedRef = useCallback(
    (el: HTMLDivElement | null) => {
      containerRef.current = el;
      registerPageEl(pageNumber, el);
    },
    [pageNumber, registerPageEl]
  );

  // Lazy trigger page rendering when within 600px of viewport
  useEffect(() => {
    if (shouldRender) {
      return;
    }
    const el = containerRef.current;
    if (!el || typeof IntersectionObserver === "undefined") {
      setShouldRender(true);
      return;
    }
    const observer = new IntersectionObserver(
      (entries) => {
        if (entries.some((entry) => entry.isIntersecting)) {
          setShouldRender(true);
          observer.disconnect();
        }
      },
      { rootMargin: "600px 0px" }
    );
    observer.observe(el);
    return () => observer.disconnect();
  }, [shouldRender]);

  const activeRenderRef = useRef<{ task: RenderTask; promise: Promise<void> } | null>(null);

  // Render PDF page onto HiDPI canvas; strictly serialize renders on the same canvas across zoom/resize
  useEffect(() => {
    if (!shouldRender) {
      return;
    }
    let cancelled = false;
    let localTask: RenderTask | null = null;

    const cancelAndAwaitActiveRender = async () => {
      const previous = activeRenderRef.current;
      if (!previous) {
        return;
      }
      try {
        previous.task.cancel();
      } catch {
        // Ignore if task already settled.
      }
      await previous.promise.catch(() => {});
      if (activeRenderRef.current === previous) {
        activeRenderRef.current = null;
      }
    };

    const renderPage = async () => {
      try {
        await cancelAndAwaitActiveRender();
        if (cancelled) {
          return;
        }

        const page = await pdfDoc.getPage(pageNumber);
        if (cancelled) {
          return;
        }

        await cancelAndAwaitActiveRender();
        if (cancelled) {
          return;
        }

        const canvas = canvasRef.current;
        if (!canvas) {
          return;
        }
        const ctx = canvas.getContext("2d");
        if (!ctx) {
          return;
        }

        const viewport = page.getViewport({ scale });
        const dpr = Math.min(
          typeof window !== "undefined" && window.devicePixelRatio ? window.devicePixelRatio : 1,
          2
        );
        const cssWidth = Math.max(1, Math.floor(viewport.width));
        const cssHeight = Math.max(1, Math.floor(viewport.height));

        canvas.width = Math.max(1, Math.floor(viewport.width * dpr));
        canvas.height = Math.max(1, Math.floor(viewport.height * dpr));
        canvas.style.width = `${cssWidth}px`;
        canvas.style.height = `${cssHeight}px`;

        setRenderedSize({ width: cssWidth, height: cssHeight });
        setPageError(null);

        const transform = dpr !== 1 ? [dpr, 0, 0, dpr, 0, 0] : undefined;
        const task = page.render({
          canvas,
          canvasContext: ctx,
          viewport,
          transform,
        });
        localTask = task;
        const entry = {
          task,
          promise: task.promise.then(
            () => undefined,
            () => undefined
          ),
        };
        activeRenderRef.current = entry;

        try {
          await task.promise;
        } finally {
          if (activeRenderRef.current === entry) {
            activeRenderRef.current = null;
          }
        }
      } catch (err) {
        if (cancelled) {
          return;
        }
        const name =
          typeof err === "object" && err !== null && "name" in err
            ? String((err as { name?: unknown }).name)
            : "";
        if (name === "RenderingCancelledException") {
          return;
        }
        setPageError(`第 ${pageNumber} 页渲染失败`);
      }
    };

    void renderPage();

    return () => {
      cancelled = true;
      const taskToCancel = localTask ?? activeRenderRef.current?.task ?? null;
      if (taskToCancel) {
        try {
          taskToCancel.cancel();
        } catch {
          // Ignore cancel errors if task already settled.
        }
      }
    };
  }, [pdfDoc, pageNumber, scale, shouldRender]);

  // Release canvas bitmap memory on unmount
  useEffect(() => {
    return () => {
      const active = activeRenderRef.current;
      if (active) {
        try {
          active.task.cancel();
        } catch {
          // Ignore cancel errors if task already settled.
        }
        activeRenderRef.current = null;
      }
      const canvas = canvasRef.current;
      if (canvas) {
        canvas.width = 0;
        canvas.height = 0;
      }
    };
  }, []);

  const displayWidth = renderedSize?.width ?? Math.floor(estimatedWidth * scale);
  const displayHeight = renderedSize?.height ?? Math.floor(estimatedHeight * scale);

  return (
    <div
      ref={setCombinedRef}
      data-pdf-page={pageNumber}
      className="relative mx-auto mb-6 flex flex-col items-center"
    >
      <div
        className="relative overflow-hidden border border-slate-300/90 bg-white shadow-sm"
        style={{
          width: `${displayWidth}px`,
          minHeight: `${displayHeight}px`,
        }}
      >
        <canvas ref={canvasRef} className="block" />
        {!shouldRender && (
          <div className="absolute inset-0 flex items-center justify-center bg-slate-50/70 text-xs text-slate-400">
            第 {pageNumber} 页
          </div>
        )}
        {pageError && (
          <div className="absolute inset-0 flex items-center justify-center bg-rose-50/90 p-4 text-xs text-rose-700">
            {pageError}
          </div>
        )}
      </div>
      <span className="mt-1.5 text-[11px] text-slate-400">第 {pageNumber} 页</span>
    </div>
  );
}

export function PdfPreviewPane({
  sessionId,
  editCursor,
  isNativePdf = false,
  initialPage,
  onFallbackToSimplified,
  fallbackLabel = "返回审校视图",
}: PdfPreviewPaneProps) {
  const [status, setStatus] = useState<"loading" | "ready" | "error">("loading");
  const [errorStatus, setErrorStatus] = useState<number | null>(null);
  const [errorMessage, setErrorMessage] = useState<string | null>(null);

  const [pdfDoc, setPdfDoc] = useState<PDFDocumentProxy | null>(null);
  const [numPages, setNumPages] = useState(0);
  const [basePageSize, setBasePageSize] = useState({
    width: DEFAULT_PDF_PAGE_WIDTH,
    height: DEFAULT_PDF_PAGE_HEIGHT,
  });

  const [zoomMode, setZoomMode] = useState<PdfZoomMode>("fit");
  const [customScale, setCustomScale] = useState<number | null>(null);
  const [viewportWidth, setViewportWidth] = useState(860);

  const [currentPage, setCurrentPage] = useState(1);
  const [pageInput, setPageInput] = useState("1");

  const [loadedEditCursor, setLoadedEditCursor] = useState<number | null>(null);
  const [reloadNonce, setReloadNonce] = useState(0);

  const viewportRef = useRef<HTMLDivElement | null>(null);
  const pageRefs = useRef<Map<number, HTMLDivElement>>(new Map());
  const loadSeqRef = useRef(0);
  const latestEditCursorRef = useRef(editCursor);
  latestEditCursorRef.current = editCursor;

  const isStale =
    !isNativePdf &&
    status === "ready" &&
    editCursor !== undefined &&
    loadedEditCursor !== null &&
    editCursor !== loadedEditCursor;

  const effectiveScale = useMemo(() => {
    if (customScale !== null) {
      return customScale;
    }
    if (zoomMode === "fit") {
      const usableWidth = Math.max(320, viewportWidth - 56);
      const ratio = usableWidth / Math.max(240, basePageSize.width);
      return Math.max(0.5, Math.min(2.0, Number(ratio.toFixed(3))));
    }
    return zoomMode;
  }, [zoomMode, customScale, viewportWidth, basePageSize.width]);

  const registerPageEl = useCallback((pageNumber: number, el: HTMLDivElement | null) => {
    if (el) {
      pageRefs.current.set(pageNumber, el);
    } else {
      pageRefs.current.delete(pageNumber);
    }
  }, []);

  const jumpToPage = useCallback(
    (targetPage: number) => {
      if (numPages <= 0) {
        return;
      }
      const clamped = Math.max(1, Math.min(numPages, Math.trunc(targetPage)));
      setCurrentPage(clamped);
      setPageInput(String(clamped));
      const el = pageRefs.current.get(clamped);
      if (el && typeof el.scrollIntoView === "function") {
        el.scrollIntoView({ behavior: "smooth", block: "start" });
      }
    },
    [numPages]
  );

  // Measure viewport width for "fit width" zoom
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

  // Fetch preview.pdf and open via PDF.js local worker
  useEffect(() => {
    const seq = ++loadSeqRef.current;
    const controller = new AbortController();
    const requestedCursor = latestEditCursorRef.current ?? null;

    let activeLoadingTask: PDFDocumentLoadingTask | null = null;

    setStatus("loading");
    setErrorStatus(null);
    setErrorMessage(null);
    setPdfDoc(null);
    setNumPages(0);
    setCurrentPage(1);
    setPageInput("1");

    const loadPdf = async () => {
      try {
        const response = await fetch(getPreviewPdfUrl(sessionId), {
          method: "GET",
          cache: "no-store",
          signal: controller.signal,
        });

        if (!response.ok) {
          const detail = await parsePdfError(response);
          if (controller.signal.aborted || seq !== loadSeqRef.current) {
            return;
          }
          setErrorStatus(response.status);
          setErrorMessage(detail);
          setStatus("error");
          return;
        }

        const arrayBuffer = await response.arrayBuffer();
        if (controller.signal.aborted || seq !== loadSeqRef.current) {
          return;
        }

        const loadingTask = pdfjsLib.getDocument({
          data: new Uint8Array(arrayBuffer),
        });
        activeLoadingTask = loadingTask;

        const doc = await loadingTask.promise;
        if (controller.signal.aborted || seq !== loadSeqRef.current) {
          void Promise.resolve(loadingTask.destroy()).catch(() => {});
          return;
        }

        if (doc.numPages > 0) {
          const firstPage = await doc.getPage(1);
          if (controller.signal.aborted || seq !== loadSeqRef.current) {
            void Promise.resolve(loadingTask.destroy()).catch(() => {});
            return;
          }
          const vp1 = firstPage.getViewport({ scale: 1 });
          setBasePageSize({
            width: Math.max(240, Math.round(vp1.width)),
            height: Math.max(320, Math.round(vp1.height)),
          });
        }

        setPdfDoc(doc);
        setNumPages(doc.numPages);
        setLoadedEditCursor(requestedCursor);
        setStatus("ready");
      } catch (err) {
        if (controller.signal.aborted || seq !== loadSeqRef.current) {
          return;
        }
        const message =
          err instanceof Error && err.message
            ? err.message
            : "PDF 预览加载失败，请重试或切换至其他视图。";
        setErrorMessage(message);
        setStatus("error");
      }
    };

    void loadPdf();

    return () => {
      controller.abort();
      if (activeLoadingTask) {
        void Promise.resolve(activeLoadingTask.destroy()).catch(() => {});
      }
    };
  }, [sessionId, reloadNonce]);

  // Honor initialPage once loaded
  useEffect(() => {
    if (status === "ready" && initialPage && initialPage >= 1 && initialPage <= numPages) {
      jumpToPage(initialPage);
    }
  }, [status, initialPage, numPages, jumpToPage]);

  // Track currently visible page while scrolling
  useEffect(() => {
    const vp = viewportRef.current;
    if (!vp || status !== "ready" || numPages <= 0) {
      return;
    }
    let rafId = 0;
    const handleScroll = () => {
      if (rafId) {
        return;
      }
      rafId = requestAnimationFrame(() => {
        rafId = 0;
        const vpRect = vp.getBoundingClientRect();
        const midY = vpRect.top + vpRect.height * 0.35;
        let closestPage: number | null = null;
        let closestDist = Number.POSITIVE_INFINITY;

        for (const [pageNo, el] of pageRefs.current.entries()) {
          const rect = el.getBoundingClientRect();
          const pageCenter = rect.top + rect.height / 2;
          const dist = Math.abs(pageCenter - midY);
          if (dist < closestDist) {
            closestDist = dist;
            closestPage = pageNo;
          }
        }
        if (closestPage !== null) {
          setCurrentPage(closestPage);
          setPageInput(String(closestPage));
        }
      });
    };

    vp.addEventListener("scroll", handleScroll, { passive: true });
    return () => {
      vp.removeEventListener("scroll", handleScroll);
      if (rafId) {
        cancelAnimationFrame(rafId);
      }
    };
  }, [status, numPages]);

  const handleStepZoom = (direction: -1 | 1) => {
    const current = effectiveScale;
    const target =
      direction > 0
        ? (NUMERIC_ZOOMS.find((z) => z > current + 0.04) ??
          NUMERIC_ZOOMS[NUMERIC_ZOOMS.length - 1])
        : ([...NUMERIC_ZOOMS].reverse().find((z) => z < current - 0.04) ?? NUMERIC_ZOOMS[0]);

    if (target === 0.75 || target === 1 || target === 1.25 || target === 1.5) {
      setCustomScale(null);
      setZoomMode(target);
    } else {
      setCustomScale(target);
    }
  };

  const handleSelectZoomPreset = (preset: PdfZoomMode) => {
    setCustomScale(null);
    setZoomMode(preset);
  };

  const handlePageSubmit = (e: React.FormEvent) => {
    e.preventDefault();
    const parsed = Number.parseInt(pageInput.trim(), 10);
    if (Number.isFinite(parsed)) {
      jumpToPage(parsed);
    } else {
      setPageInput(String(currentPage));
    }
  };

  const pageNumbers = useMemo(
    () => Array.from({ length: numPages }, (_, idx) => idx + 1),
    [numPages]
  );

  return (
    <section
      aria-label="1:1 PDF 打印版预览"
      className="flex min-h-0 flex-1 flex-col bg-[#f3f5f8]"
    >
      {/* Top toolbar */}
      <div className="flex flex-wrap items-center justify-between gap-2 border-b border-slate-200 bg-white/95 px-4 py-2 text-xs text-slate-600">
        {/* Page navigation */}
        <div className="flex items-center gap-1.5">
          <span className="mr-1 font-medium text-slate-800">
            {isNativePdf ? "PDF 原件预览" : "1:1 打印版 PDF"}
          </span>
          <button
            type="button"
            aria-label="上一页"
            disabled={status !== "ready" || currentPage <= 1}
            onClick={() => jumpToPage(currentPage - 1)}
            className="rounded-md border border-slate-200 bg-white p-1 text-slate-600 hover:bg-slate-50 disabled:cursor-not-allowed disabled:opacity-45"
          >
            <ChevronLeft className="h-3.5 w-3.5" />
          </button>
          <form onSubmit={handlePageSubmit} className="inline-flex items-center gap-1">
            <input
              type="text"
              inputMode="numeric"
              aria-label="跳转到页码"
              disabled={status !== "ready" || numPages <= 0}
              value={pageInput}
              onChange={(e) => setPageInput(e.target.value)}
              onBlur={() => {
                const parsed = Number.parseInt(pageInput.trim(), 10);
                if (Number.isFinite(parsed) && parsed !== currentPage) {
                  jumpToPage(parsed);
                } else {
                  setPageInput(String(currentPage));
                }
              }}
              className="w-11 rounded-md border border-slate-200 bg-white px-1.5 py-0.5 text-center text-xs text-slate-800 focus:border-blue-500 focus:outline-none disabled:bg-slate-50"
            />
            <span className="text-slate-400">/ {numPages || "-"}</span>
          </form>
          <button
            type="button"
            aria-label="下一页"
            disabled={status !== "ready" || currentPage >= numPages}
            onClick={() => jumpToPage(currentPage + 1)}
            className="rounded-md border border-slate-200 bg-white p-1 text-slate-600 hover:bg-slate-50 disabled:cursor-not-allowed disabled:opacity-45"
          >
            <ChevronRight className="h-3.5 w-3.5" />
          </button>
        </div>

        {/* Zoom controls + refresh */}
        <div className="flex flex-wrap items-center gap-1.5">
          <button
            type="button"
            aria-label="缩小"
            disabled={status !== "ready" || effectiveScale <= NUMERIC_ZOOMS[0]}
            onClick={() => handleStepZoom(-1)}
            className="rounded-md border border-slate-200 bg-white p-1 text-slate-600 hover:bg-slate-50 disabled:opacity-45"
          >
            <ZoomOut className="h-3.5 w-3.5" />
          </button>
          <div
            role="group"
            aria-label="PDF 缩放比例"
            className="inline-flex items-center rounded-lg border border-slate-200 bg-slate-50 p-0.5"
          >
            {ZOOM_PRESETS.map((opt) => {
              const active = customScale === null && zoomMode === opt.value;
              return (
                <button
                  key={String(opt.value)}
                  type="button"
                  onClick={() => handleSelectZoomPreset(opt.value)}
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
            aria-label="放大"
            disabled={
              status !== "ready" || effectiveScale >= NUMERIC_ZOOMS[NUMERIC_ZOOMS.length - 1]
            }
            onClick={() => handleStepZoom(1)}
            className="rounded-md border border-slate-200 bg-white p-1 text-slate-600 hover:bg-slate-50 disabled:opacity-45"
          >
            <ZoomIn className="h-3.5 w-3.5" />
          </button>
          <button
            type="button"
            onClick={() => setReloadNonce((n) => n + 1)}
            disabled={status === "loading"}
            className="inline-flex items-center gap-1 rounded-lg border border-slate-200 bg-white px-2 py-1 text-[11px] font-medium text-slate-600 hover:bg-slate-50 hover:text-slate-900 disabled:opacity-50"
          >
            <RefreshCw className={`h-3 w-3 ${status === "loading" ? "animate-spin" : ""}`} />
            刷新
          </button>
        </div>
      </div>

      {/* Stale edit_cursor banner */}
      {isStale && (
        <div
          role="status"
          data-testid="pdf-stale-banner"
          className="flex flex-wrap items-center justify-between gap-2 border-b border-amber-200 bg-amber-50 px-4 py-2 text-xs text-amber-900"
        >
          <span>文档已更新，点击刷新 1:1 打印版</span>
          <button
            type="button"
            onClick={() => setReloadNonce((n) => n + 1)}
            className="inline-flex items-center gap-1 rounded-md bg-amber-600 px-2.5 py-1 text-xs font-medium text-white hover:bg-amber-700"
          >
            <RefreshCw className="h-3 w-3" />
            刷新 1:1 打印版
          </button>
        </div>
      )}

      {/* Scrollable PDF canvas stream */}
      <div
        ref={viewportRef}
        className="workbench-scroll min-h-0 flex-1 overflow-auto px-4 py-6"
      >
        {status === "loading" && (
          <div className="flex flex-col items-center justify-center gap-2 py-20 text-sm text-slate-500">
            <Loader2 className="h-6 w-6 animate-spin text-blue-600" />
            <span>
              {isNativePdf
                ? "正在加载 PDF 文档..."
                : "正在生成并加载 1:1 打印版 PDF，请稍候..."}
            </span>
          </div>
        )}

        {status === "error" && (
          <div
            data-testid="pdf-preview-error"
            className="mx-auto my-12 max-w-md rounded-xl border border-amber-200 bg-white p-6 text-center shadow-xs"
          >
            <FileWarning className="mx-auto h-8 w-8 text-amber-500" />
            <h2 className="mt-3 text-sm font-semibold text-slate-900">
              {errorStatus === 503 ? "1:1 打印版暂不可用" : "PDF 预览加载失败"}
            </h2>
            <p className="mt-1.5 text-xs leading-5 text-slate-600">
              {errorMessage || "暂时无法加载 PDF 预览，请稍后重试。"}
            </p>
            <div className="mt-4 flex flex-wrap items-center justify-center gap-2">
              <button
                type="button"
                onClick={() => setReloadNonce((n) => n + 1)}
                className="inline-flex items-center gap-1 rounded-lg border border-slate-200 bg-white px-3 py-1.5 text-xs font-medium text-slate-700 hover:bg-slate-50"
              >
                <RefreshCw className="h-3.5 w-3.5" />
                重新尝试
              </button>
              {onFallbackToSimplified && (
                <button
                  type="button"
                  onClick={onFallbackToSimplified}
                  className="inline-flex items-center gap-1 rounded-lg bg-blue-600 px-3 py-1.5 text-xs font-medium text-white hover:bg-blue-700"
                >
                  {fallbackLabel}
                </button>
              )}
            </div>
          </div>
        )}

        {status === "ready" && pdfDoc && (
          <div>
            {pageNumbers.map((pageNo) => (
              <PdfPageCanvas
                key={`${sessionId}-${reloadNonce}-${pageNo}`}
                pdfDoc={pdfDoc}
                pageNumber={pageNo}
                scale={effectiveScale}
                estimatedWidth={basePageSize.width}
                estimatedHeight={basePageSize.height}
                registerPageEl={registerPageEl}
              />
            ))}
          </div>
        )}
      </div>
    </section>
  );
}
