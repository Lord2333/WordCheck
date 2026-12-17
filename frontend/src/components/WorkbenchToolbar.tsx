import {
  ChevronDown,
  Download,
  Eye,
  FileText,
  Loader2,
  Lock,
  Play,
  Redo2,
  RotateCcw,
  Shield,
  Square,
  Undo2,
  Upload,
} from "lucide-react";
import { useEffect, useRef, useState } from "react";
import type {
  ExportMode,
  LlmEndpoint,
  ReviewMode,
  ReviewProfile,
  RuntimeStatus,
  SessionDetail,
} from "../api/types";

export type ReviewProgressStatus = "running" | "done" | "error" | "cancelled";

export interface ReviewProgressState {
  percent: number;
  stage: string;
  message: string;
  status: ReviewProgressStatus;
}

export interface WorkbenchToolbarProps {
  runtimeStatus: RuntimeStatus;
  session: SessionDetail | null;
  profiles: ReviewProfile[];
  selectedProfileId: string;
  onProfileChange: (profileId: string) => void;
  mode: ReviewMode;
  onModeChange: (mode: ReviewMode) => void;
  endpoints: LlmEndpoint[];
  selectedEndpointId: string;
  onEndpointChange: (endpointId: string) => void;
  useDesensitize: boolean;
  onUseDesensitizeChange: (enabled: boolean) => void;
  summaryCheck: boolean;
  onSummaryCheckChange: (enabled: boolean) => void;
  isUploading: boolean;
  isReviewing: boolean;
  reviewProgress: ReviewProgressState | null;
  onUploadFile: (file: File) => void;
  onOpenDesensitizePreview: () => void;
  onStartReview: () => void;
  onStopReview: () => void;
  onRetryFailedChunks: () => void;
  onUndo: () => void;
  onRedo: () => void;
  onExport: (mode: ExportMode) => void;
  isExporting: boolean;
}

interface ExportOption {
  mode: ExportMode;
  label: string;
  description: string;
  requiresDocx?: boolean;
  forbidsPdf?: boolean;
}

const EXPORT_OPTIONS: ExportOption[] = [
  {
    mode: "modified_docx",
    label: "修改版 .docx",
    description: "应用已采纳替换与手动微调，保留原格式",
    requiresDocx: true,
  },
  {
    mode: "commented_edited_docx",
    label: "带批注 .docx（已改版+剩余问题）",
    description: "回写已改正文，并将剩余待处理问题挂为 Word 批注",
    requiresDocx: true,
  },
  {
    mode: "commented_original_docx",
    label: "带批注 .docx（未改动原稿+全量问题）",
    description: "原稿一字不改，挂载全部未忽略问题批注供原作者自改",
    requiresDocx: true,
  },
  {
    mode: "modified_text",
    label: "修改版文本",
    description: "导出修改后的纯文本 / Markdown 文件",
    forbidsPdf: true,
  },
  {
    mode: "summary_xlsx",
    label: "审校意见表 (.xlsx)",
    description: "结构化 Excel 审校意见汇总表",
  },
  {
    mode: "summary_md",
    label: "审校意见表 (.md)",
    description: "Markdown 格式审校意见清单",
  },
];

export function WorkbenchToolbar({
  runtimeStatus,
  session,
  profiles,
  selectedProfileId,
  onProfileChange,
  mode,
  onModeChange,
  endpoints,
  selectedEndpointId,
  onEndpointChange,
  useDesensitize,
  onUseDesensitizeChange,
  summaryCheck,
  onSummaryCheckChange,
  isUploading,
  isReviewing,
  reviewProgress,
  onUploadFile,
  onOpenDesensitizePreview,
  onStartReview,
  onStopReview,
  onRetryFailedChunks,
  onUndo,
  onRedo,
  onExport,
  isExporting,
}: WorkbenchToolbarProps) {
  const fileInputRef = useRef<HTMLInputElement | null>(null);
  const exportMenuRef = useRef<HTMLDivElement | null>(null);
  const [exportOpen, setExportOpen] = useState(false);

  const isOfflineLocked = runtimeStatus.offline_only;
  const effectiveMode: ReviewMode = isOfflineLocked ? "offline" : mode;
  const failedCount = session?.failed_chunks.length ?? 0;

  useEffect(() => {
    if (!exportOpen) {
      return;
    }
    const handleOutsideClick = (event: MouseEvent) => {
      if (exportMenuRef.current && !exportMenuRef.current.contains(event.target as Node)) {
        setExportOpen(false);
      }
    };
    const handleKeyDown = (event: KeyboardEvent) => {
      if (event.key === "Escape") {
        setExportOpen(false);
      }
    };
    document.addEventListener("mousedown", handleOutsideClick);
    document.addEventListener("keydown", handleKeyDown);
    return () => {
      document.removeEventListener("mousedown", handleOutsideClick);
      document.removeEventListener("keydown", handleKeyDown);
    };
  }, [exportOpen]);

  const isExportModeDisabled = (opt: ExportOption): boolean => {
    if (!session) {
      return true;
    }
    if (opt.requiresDocx && session.file_format !== "docx") {
      return true;
    }
    if (opt.forbidsPdf && session.file_format === "pdf") {
      return true;
    }
    return false;
  };

  return (
    <div className="border-b border-slate-200 bg-white px-4 py-2.5 shadow-[0_1px_2px_rgba(15,23,42,0.03)]">
      <div className="flex flex-wrap items-center justify-between gap-2.5">
        {/* Left group: Upload, current doc, profile, mode */}
        <div className="flex flex-wrap items-center gap-2">
          <input
            ref={fileInputRef}
            type="file"
            accept=".docx,.md,.txt,.pdf"
            className="hidden"
            onChange={(e) => {
              const file = e.target.files?.[0];
              if (file) {
                onUploadFile(file);
                e.target.value = "";
              }
            }}
          />
          <button
            type="button"
            onClick={() => fileInputRef.current?.click()}
            disabled={isUploading || isReviewing}
            className="inline-flex items-center gap-1.5 rounded-lg border border-slate-300 bg-white px-3 py-1.5 text-xs font-medium text-slate-700 hover:bg-slate-50 disabled:cursor-not-allowed disabled:opacity-50"
          >
            {isUploading ? (
              <Loader2 className="h-3.5 w-3.5 animate-spin text-blue-600" />
            ) : (
              <Upload className="h-3.5 w-3.5 text-slate-500" />
            )}
            上传报告
          </button>

          {session && (
            <div
              className="hidden max-w-[200px] items-center gap-1.5 rounded-md bg-slate-100/90 px-2.5 py-1 text-xs text-slate-700 xl:flex"
              title={session.filename}
            >
              <FileText className="h-3.5 w-3.5 shrink-0 text-slate-500" />
              <span className="truncate font-medium">{session.filename}</span>
              <span className="shrink-0 rounded bg-white px-1 py-0.5 font-mono text-[10px] uppercase text-slate-500">
                {session.file_format}
              </span>
            </div>
          )}

          {/* Profile selector */}
          <label className="inline-flex items-center gap-1.5 text-xs text-slate-600">
            <span className="text-slate-500">规则包</span>
            <select
              aria-label="规则包"
              value={selectedProfileId}
              onChange={(e) => onProfileChange(e.target.value)}
              disabled={isReviewing}
              className="rounded-lg border border-slate-200 bg-slate-50/70 px-2.5 py-1.5 text-xs font-medium text-slate-800 focus:border-blue-500 focus:bg-white focus:outline-none disabled:opacity-50"
            >
              {profiles.length === 0 ? (
                <option value="default">默认规则包</option>
              ) : (
                profiles.map((p) => (
                  <option key={p.id} value={p.id}>
                    {p.name}
                  </option>
                ))
              )}
            </select>
          </label>

          {/* Session mode switch */}
          <div
            className="inline-flex items-center rounded-lg border border-slate-200 bg-slate-100/80 p-0.5"
            role="group"
            aria-label="审校运行模式"
          >
            <button
              type="button"
              onClick={() => onModeChange("offline")}
              disabled={isReviewing}
              aria-pressed={effectiveMode === "offline"}
              className={`rounded-md px-2.5 py-1 text-xs font-medium transition ${
                effectiveMode === "offline"
                  ? "bg-white text-slate-900 shadow-xs"
                  : "text-slate-600 hover:text-slate-900"
              }`}
            >
              纯离线
            </button>
            <button
              type="button"
              onClick={() => {
                if (!isOfflineLocked) {
                  onModeChange("hybrid");
                }
              }}
              disabled={isOfflineLocked || isReviewing}
              aria-pressed={effectiveMode === "hybrid"}
              title={
                isOfflineLocked
                  ? "服务已启用 --offline-only 硬锁，全局禁止调用大模型"
                  : "结合本地离线引擎与 OpenAI v1 兼容大模型进行深度审核"
              }
              className={`inline-flex items-center gap-1 rounded-md px-2.5 py-1 text-xs font-medium transition ${
                effectiveMode === "hybrid"
                  ? "bg-violet-600 text-white shadow-xs"
                  : "text-slate-600 hover:text-slate-900"
              } disabled:cursor-not-allowed disabled:opacity-50`}
            >
              {isOfflineLocked && <Lock className="h-3 w-3" />}
              离线+大模型
            </button>
          </div>

          {isOfflineLocked && (
            <span
              className="inline-flex items-center gap-1 rounded-md border border-emerald-200 bg-emerald-50 px-2 py-1 text-[11px] font-medium text-emerald-700"
              title="启动参数 --offline-only 已激活，禁止一切大模型请求"
            >
              <Lock className="h-3 w-3" />
              离线硬锁
            </span>
          )}

          {!isOfflineLocked && runtimeStatus.lan_llm_only && (
            <span
              className="inline-flex items-center gap-1 rounded-md border border-amber-200 bg-amber-50 px-2 py-1 text-[11px] font-medium text-amber-800"
              title="启动参数 --lan-llm-only 已激活，仅允许访问本机或内网私有地址模型"
            >
              <Shield className="h-3 w-3" />
              仅内网模型
            </span>
          )}

          {/* Hybrid LLM options */}
          {!isOfflineLocked && effectiveMode === "hybrid" && (
            <div className="flex flex-wrap items-center gap-2 border-l border-slate-200 pl-2">
              <select
                aria-label="大模型端点"
                value={selectedEndpointId}
                onChange={(e) => onEndpointChange(e.target.value)}
                disabled={isReviewing}
                className="max-w-[160px] rounded-lg border border-violet-200 bg-violet-50/40 px-2 py-1.5 text-xs text-slate-800 focus:border-violet-500 focus:bg-white focus:outline-none disabled:opacity-50"
              >
                <option value="">默认端点</option>
                {endpoints.map((ep) => (
                  <option key={ep.id} value={ep.id}>
                    {ep.name} ({ep.model})
                  </option>
                ))}
              </select>

              <label className="inline-flex cursor-pointer items-center gap-1 text-xs text-slate-600">
                <input
                  type="checkbox"
                  checked={summaryCheck}
                  onChange={(e) => onSummaryCheckChange(e.target.checked)}
                  disabled={isReviewing}
                  className="rounded border-slate-300 text-violet-600 focus:ring-violet-500"
                />
                摘要一致性
              </label>
            </div>
          )}

          {/* Desensitization toggle & preview */}
          <div className="flex items-center gap-1.5 border-l border-slate-200 pl-2">
            <label className="inline-flex cursor-pointer items-center gap-1 text-xs text-slate-600">
              <input
                type="checkbox"
                checked={useDesensitize}
                onChange={(e) => onUseDesensitizeChange(e.target.checked)}
                disabled={isReviewing || isOfflineLocked}
                className="rounded border-slate-300 text-indigo-600 focus:ring-indigo-500 disabled:opacity-50"
              />
              发送前脱敏
            </label>
            <button
              type="button"
              onClick={onOpenDesensitizePreview}
              disabled={!session}
              className="inline-flex items-center gap-1 rounded-md border border-slate-200 bg-slate-50 px-2 py-1 text-xs font-medium text-slate-700 hover:bg-slate-100 disabled:cursor-not-allowed disabled:opacity-50"
            >
              <Eye className="h-3.5 w-3.5 text-indigo-600" />
              脱敏预览
            </button>
          </div>
        </div>

        {/* Right group: Review start/stop, retry failed chunks, undo/redo, export */}
        <div className="flex flex-wrap items-center gap-2">
          {!isReviewing ? (
            <button
              type="button"
              onClick={onStartReview}
              disabled={!session}
              className="inline-flex items-center gap-1.5 rounded-lg bg-blue-600 px-3.5 py-1.5 text-xs font-semibold text-white shadow-xs hover:bg-blue-700 disabled:cursor-not-allowed disabled:opacity-50"
            >
              <Play className="h-3.5 w-3.5 fill-current" />
              开始检验
            </button>
          ) : (
            <button
              type="button"
              onClick={onStopReview}
              className="inline-flex items-center gap-1.5 rounded-lg bg-rose-600 px-3.5 py-1.5 text-xs font-semibold text-white shadow-xs hover:bg-rose-700"
            >
              <Square className="h-3.5 w-3.5 fill-current" />
              停止检验
            </button>
          )}

          {failedCount > 0 && !isReviewing && (
            <button
              type="button"
              onClick={onRetryFailedChunks}
              disabled={isOfflineLocked}
              title={
                isOfflineLocked
                  ? "纯离线锁定模式下无法重试大模型分块"
                  : `重试 ${failedCount} 个失败的大模型分块`
              }
              className="inline-flex items-center gap-1.5 rounded-lg border border-amber-300 bg-amber-50 px-2.5 py-1.5 text-xs font-medium text-amber-800 hover:bg-amber-100 disabled:cursor-not-allowed disabled:opacity-50"
            >
              <RotateCcw className="h-3.5 w-3.5" />
              重试失败分块 ({failedCount})
            </button>
          )}

          {/* Undo / Redo */}
          <div className="inline-flex items-center rounded-lg border border-slate-200 bg-white">
            <button
              type="button"
              onClick={onUndo}
              disabled={!session?.can_undo || isReviewing}
              title="撤销上一步修改"
              className="inline-flex items-center gap-1 rounded-l-lg px-2.5 py-1.5 text-xs font-medium text-slate-700 hover:bg-slate-50 disabled:cursor-not-allowed disabled:opacity-40"
            >
              <Undo2 className="h-3.5 w-3.5" />
              撤销
            </button>
            <div className="h-4 w-px bg-slate-200" />
            <button
              type="button"
              onClick={onRedo}
              disabled={!session?.can_redo || isReviewing}
              title="重做修改"
              className="inline-flex items-center gap-1 rounded-r-lg px-2.5 py-1.5 text-xs font-medium text-slate-700 hover:bg-slate-50 disabled:cursor-not-allowed disabled:opacity-40"
            >
              <Redo2 className="h-3.5 w-3.5" />
              重做
            </button>
          </div>

          {/* Export dropdown */}
          <div className="relative" ref={exportMenuRef}>
            <button
              type="button"
              onClick={() => setExportOpen((prev) => !prev)}
              disabled={!session || isExporting}
              aria-expanded={exportOpen}
              aria-haspopup="menu"
              className="inline-flex items-center gap-1.5 rounded-lg border border-slate-300 bg-white px-3 py-1.5 text-xs font-medium text-slate-700 hover:bg-slate-50 disabled:cursor-not-allowed disabled:opacity-50"
            >
              {isExporting ? (
                <Loader2 className="h-3.5 w-3.5 animate-spin text-blue-600" />
              ) : (
                <Download className="h-3.5 w-3.5 text-slate-500" />
              )}
              导出
              <ChevronDown className="h-3.5 w-3.5 text-slate-400" />
            </button>

            {exportOpen && (
              <div
                aria-label="导出选项"
                className="absolute right-0 z-30 mt-1.5 w-72 overflow-hidden rounded-xl border border-slate-200 bg-white py-1 shadow-xl"
              >
                {EXPORT_OPTIONS.map((opt, idx) => {
                  const disabled = isExportModeDisabled(opt);
                  return (
                    <div key={opt.mode}>
                      {idx === 3 && <div className="my-1 border-t border-slate-100" />}
                      <button
                        type="button"
                        disabled={disabled}
                        onClick={() => {
                          setExportOpen(false);
                          onExport(opt.mode);
                        }}
                        className="flex w-full flex-col items-start px-3.5 py-2 text-left transition hover:bg-slate-50 disabled:cursor-not-allowed disabled:opacity-45 disabled:hover:bg-transparent"
                      >
                        <span className="text-xs font-medium text-slate-800">{opt.label}</span>
                        <span className="mt-0.5 text-[11px] text-slate-500">
                          {disabled && opt.requiresDocx
                            ? "仅支持 .docx 格式报告"
                            : disabled && opt.forbidsPdf
                              ? "PDF 为只读审校，不支持文本回写"
                              : opt.description}
                        </span>
                      </button>
                    </div>
                  );
                })}
              </div>
            )}
          </div>
        </div>
      </div>

      {/* Live SSE progress bar */}
      {(isReviewing || reviewProgress) && (() => {
        const progressStatus: ReviewProgressStatus =
          reviewProgress?.status ?? (isReviewing ? "running" : "done");
        const barColorClass =
          progressStatus === "running"
            ? "bg-blue-600"
            : progressStatus === "done"
              ? "bg-emerald-500"
              : progressStatus === "cancelled"
                ? "bg-amber-500"
                : "bg-rose-500";
        const messageColorClass =
          progressStatus === "error"
            ? "text-rose-600"
            : progressStatus === "cancelled"
              ? "text-amber-700"
              : "text-slate-500";

        return (
          <div className="mt-2.5 flex items-center gap-3 border-t border-slate-100 pt-2">
            <div className="h-1.5 flex-1 overflow-hidden rounded-full bg-slate-100">
              <div
                data-testid="review-progress-bar"
                data-status={progressStatus}
                className={`h-full rounded-full transition-all duration-300 ${barColorClass}`}
                style={{
                  width: `${Math.max(4, Math.min(100, reviewProgress?.percent ?? 0))}%`,
                }}
              />
            </div>
            <span className="shrink-0 font-mono text-[11px] font-semibold text-slate-600">
              {Math.round(reviewProgress?.percent ?? 0)}%
            </span>
            {reviewProgress?.message && (
              <span className={`max-w-md truncate text-xs ${messageColorClass}`}>
                {reviewProgress.message}
              </span>
            )}
          </div>
        );
      })()}
    </div>
  );
}
