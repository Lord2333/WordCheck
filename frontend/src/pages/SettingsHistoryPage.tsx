import {
  AlertCircle,
  CheckCircle2,
  Cpu,
  Download,
  ExternalLink,
  History,
  KeyRound,
  Loader2,
  Lock,
  Pencil,
  PlugZap,
  Plus,
  Printer,
  RefreshCw,
  Search,
  ShieldCheck,
  Sparkles,
  Star,
  Trash2,
  Wrench,
  X,
} from "lucide-react";
import { useCallback, useEffect, useMemo, useState } from "react";
import { ApiError, apiClient } from "../api/client";
import type {
  EndpointTestResponse,
  ExportMode,
  LlmEndpoint,
  RuntimeStatus,
  SessionStatus,
  SessionSummary,
  UpdateEndpointRequest,
} from "../api/types";

export interface SettingsHistoryPageProps {
  runtimeStatus: RuntimeStatus;
  onOpenSession: (sessionId: string) => void;
}

const SESSION_STATUS_META: Record<
  SessionStatus,
  { label: string; badgeClass: string }
> = {
  uploaded: { label: "待审校", badgeClass: "bg-slate-100 text-slate-600" },
  reviewing: { label: "审校中", badgeClass: "bg-blue-50 text-blue-700" },
  reviewed: { label: "已完成", badgeClass: "bg-emerald-50 text-emerald-700" },
  partial_failed: { label: "部分失败", badgeClass: "bg-amber-50 text-amber-800" },
  cancelled: { label: "已取消", badgeClass: "bg-slate-100 text-slate-600" },
  failed: { label: "审校失败", badgeClass: "bg-rose-50 text-rose-700" },
};

function formatError(err: unknown): string {
  if (err instanceof ApiError) {
    return err.detail;
  }
  if (err instanceof Error) {
    return err.message;
  }
  return "操作失败，请稍后重试";
}

function formatDateTime(iso: string): string {
  if (!iso) return "-";
  const date = new Date(iso);
  if (Number.isNaN(date.getTime())) {
    return iso;
  }
  return date.toLocaleString("zh-CN", {
    year: "numeric",
    month: "2-digit",
    day: "2-digit",
    hour: "2-digit",
    minute: "2-digit",
  });
}

function triggerBlobDownload(blob: Blob, filename: string): void {
  const url = URL.createObjectURL(blob);
  const anchor = document.createElement("a");
  anchor.href = url;
  anchor.download = filename;
  document.body.appendChild(anchor);
  anchor.click();
  anchor.remove();
  URL.revokeObjectURL(url);
}

export function SettingsHistoryPage({
  runtimeStatus,
  onOpenSession,
}: SettingsHistoryPageProps) {
  const [endpoints, setEndpoints] = useState<LlmEndpoint[]>([]);
  const [sessions, setSessions] = useState<SessionSummary[]>([]);
  const [loading, setLoading] = useState(true);
  const [notice, setNotice] = useState<{ kind: "info" | "error"; text: string } | null>(null);

  // Endpoint editor state
  const [editingEndpointId, setEditingEndpointId] = useState<string | null>(null);
  const [editingEndpointMaskedKey, setEditingEndpointMaskedKey] = useState("");
  const [epName, setEpName] = useState("");
  const [epBaseUrl, setEpBaseUrl] = useState("");
  const [epModel, setEpModel] = useState("");
  const [epApiKey, setEpApiKey] = useState("");
  const [epClearApiKey, setEpClearApiKey] = useState(false);
  const [epTemperature, setEpTemperature] = useState(0.1);
  const [epMaxChunkChars, setEpMaxChunkChars] = useState(3000);
  const [epConcurrency, setEpConcurrency] = useState(2);
  const [epTimeoutSec, setEpTimeoutSec] = useState(60);
  const [epIsDefault, setEpIsDefault] = useState(false);
  const [savingEndpoint, setSavingEndpoint] = useState(false);

  // Connectivity test state keyed by endpoint id
  const [testingEndpointId, setTestingEndpointId] = useState<string | null>(null);
  const [testResults, setTestResults] = useState<
    Record<string, EndpointTestResponse | { ok: false; error: string }>
  >({});

  // History search & quick export state
  const [sessionQuery, setSessionQuery] = useState("");
  const [exportingKey, setExportingKey] = useState<string | null>(null);

  const loadAll = useCallback(async () => {
    setLoading(true);
    try {
      const [loadedEps, loadedSessions] = await Promise.all([
        apiClient.listEndpoints(),
        apiClient.listSessions(),
      ]);
      setEndpoints(loadedEps);
      setSessions(loadedSessions);
    } catch (err) {
      setNotice({ kind: "error", text: `加载模型配置与历史会话失败：${formatError(err)}` });
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    let active = true;
    setLoading(true);
    Promise.all([apiClient.listEndpoints(), apiClient.listSessions()])
      .then(([loadedEps, loadedSessions]) => {
        if (!active) return;
        setEndpoints(loadedEps);
        setSessions(loadedSessions);
      })
      .catch((err) => {
        if (!active) return;
        setNotice({ kind: "error", text: `加载模型配置与历史会话失败：${formatError(err)}` });
      })
      .finally(() => {
        if (active) setLoading(false);
      });
    return () => {
      active = false;
    };
  }, []);

  const resetEndpointForm = () => {
    setEditingEndpointId(null);
    setEditingEndpointMaskedKey("");
    setEpName("");
    setEpBaseUrl("");
    setEpModel("");
    setEpApiKey("");
    setEpClearApiKey(false);
    setEpTemperature(0.1);
    setEpMaxChunkChars(3000);
    setEpConcurrency(2);
    setEpTimeoutSec(60);
    setEpIsDefault(false);
  };

  const handleApplyOllamaPreset = () => {
    setEditingEndpointId(null);
    setEditingEndpointMaskedKey("");
    setEpName("本地 Ollama");
    setEpBaseUrl("http://127.0.0.1:11434/v1");
    setEpModel("qwen2.5:7b");
    setEpApiKey("");
    setEpClearApiKey(false);
    setEpTemperature(0.1);
    setEpMaxChunkChars(3000);
    setEpConcurrency(2);
    setEpTimeoutSec(60);
    setEpIsDefault(endpoints.length === 0);
    setNotice(null);
  };

  const handleStartEditEndpoint = (ep: LlmEndpoint) => {
    setEditingEndpointId(ep.id);
    setEditingEndpointMaskedKey(ep.api_key_masked);
    setEpName(ep.name);
    setEpBaseUrl(ep.base_url);
    setEpModel(ep.model);
    // Keep plaintext key input empty so masked placeholder is never echoed or submitted
    setEpApiKey("");
    setEpClearApiKey(false);
    setEpTemperature(ep.temperature);
    setEpMaxChunkChars(ep.max_chunk_chars);
    setEpConcurrency(ep.concurrency);
    setEpTimeoutSec(ep.timeout_sec);
    setEpIsDefault(ep.is_default);
    setNotice(null);
  };

  const handleSaveEndpoint = async (e: React.FormEvent) => {
    e.preventDefault();
    const cleanName = epName.trim();
    const cleanUrl = epBaseUrl.trim();
    const cleanModel = epModel.trim();
    if (!cleanName || !cleanUrl || !cleanModel) {
      setNotice({ kind: "error", text: "请完整填写端点名称、Base URL 与模型名称" });
      return;
    }

    const safeTemp = Number.isFinite(Number(epTemperature))
      ? Math.min(2, Math.max(0, Number(epTemperature)))
      : 0.1;

    setSavingEndpoint(true);
    setNotice(null);
    try {
      if (editingEndpointId) {
        const payload: UpdateEndpointRequest = {
          name: cleanName,
          base_url: cleanUrl,
          model: cleanModel,
          temperature: safeTemp,
          max_chunk_chars: Math.max(100, Math.round(Number(epMaxChunkChars) || 3000)),
          concurrency: Math.max(1, Math.round(Number(epConcurrency) || 1)),
          timeout_sec: Math.max(5, Math.round(Number(epTimeoutSec) || 60)),
          is_default: epIsDefault,
        };
        if (epClearApiKey) {
          payload.clear_api_key = true;
        } else if (epApiKey.trim()) {
          payload.api_key = epApiKey.trim();
        }
        const updated = await apiClient.updateEndpoint(editingEndpointId, payload);
        setEndpoints((prev) =>
          prev.map((item) => {
            if (item.id === updated.id) return updated;
            return updated.is_default ? { ...item, is_default: false } : item;
          })
        );
        resetEndpointForm();
        setNotice({ kind: "info", text: `已更新大模型端点“${updated.name}”。` });
      } else {
        const created = await apiClient.createEndpoint({
          name: cleanName,
          base_url: cleanUrl,
          api_key: epApiKey.trim(),
          model: cleanModel,
          temperature: safeTemp,
          max_chunk_chars: Math.max(100, Math.round(Number(epMaxChunkChars) || 3000)),
          concurrency: Math.max(1, Math.round(Number(epConcurrency) || 1)),
          timeout_sec: Math.max(5, Math.round(Number(epTimeoutSec) || 60)),
          is_default: epIsDefault,
        });
        setEndpoints((prev) => [
          ...prev.map((item) => (created.is_default ? { ...item, is_default: false } : item)),
          created,
        ]);
        resetEndpointForm();
        setNotice({ kind: "info", text: `已新增大模型端点“${created.name}”。` });
      }
    } catch (err) {
      setNotice({ kind: "error", text: `保存端点失败：${formatError(err)}` });
    } finally {
      setSavingEndpoint(false);
    }
  };

  const handleSetDefaultEndpoint = async (ep: LlmEndpoint) => {
    setNotice(null);
    try {
      const updated = await apiClient.updateEndpoint(ep.id, { is_default: true });
      setEndpoints((prev) =>
        prev.map((item) =>
          item.id === updated.id ? updated : { ...item, is_default: false }
        )
      );
      setNotice({ kind: "info", text: `已将“${updated.name}”设为默认大模型端点。` });
    } catch (err) {
      setNotice({ kind: "error", text: `设置默认端点失败：${formatError(err)}` });
    }
  };

  const handleDeleteEndpoint = async (ep: LlmEndpoint) => {
    setNotice(null);
    try {
      await apiClient.deleteEndpoint(ep.id);
      setEndpoints((prev) => prev.filter((item) => item.id !== ep.id));
      if (editingEndpointId === ep.id) {
        resetEndpointForm();
      }
      setNotice({ kind: "info", text: `已删除端点“${ep.name}”。` });
    } catch (err) {
      setNotice({ kind: "error", text: `删除端点失败：${formatError(err)}` });
    }
  };

  const handleTestEndpoint = async (ep: LlmEndpoint) => {
    if (runtimeStatus.offline_only) return;
    setTestingEndpointId(ep.id);
    setNotice(null);
    try {
      const result = await apiClient.testEndpoint(ep.id);
      setTestResults((prev) => ({ ...prev, [ep.id]: result }));
    } catch (err) {
      setTestResults((prev) => ({
        ...prev,
        [ep.id]: { ok: false, error: formatError(err) },
      }));
    } finally {
      setTestingEndpointId(null);
    }
  };

  const handleQuickExport = async (session: SessionSummary, mode: ExportMode) => {
    const key = `${session.id}:${mode}`;
    setExportingKey(key);
    setNotice(null);
    try {
      const { blob, filename } = await apiClient.exportSession(session.id, mode);
      triggerBlobDownload(blob, filename);
      setNotice({ kind: "info", text: `已导出 ${filename}` });
    } catch (err) {
      setNotice({ kind: "error", text: `导出失败：${formatError(err)}` });
    } finally {
      setExportingKey(null);
    }
  };

  const filteredSessions = useMemo(() => {
    const q = sessionQuery.trim().toLowerCase();
    if (!q) return sessions;
    return sessions.filter(
      (s) =>
        s.filename.toLowerCase().includes(q) ||
        s.title.toLowerCase().includes(q) ||
        s.id.toLowerCase().includes(q)
    );
  }, [sessions, sessionQuery]);

  return (
    <div className="mx-auto max-w-7xl space-y-5 px-4 py-5 sm:px-6">
      {/* Page Header */}
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <h1 className="text-base font-semibold text-slate-900">大模型接入与审校历史记录</h1>
          <p className="mt-0.5 text-xs text-slate-500">
            管理 OpenAI v1 兼容端点（本机 Ollama / 内网 vLLM / 云端接口），密钥经本地 Fernet 加密存储且仅脱敏展示。
          </p>
        </div>
        <button
          type="button"
          onClick={() => void loadAll()}
          disabled={loading}
          className="inline-flex items-center gap-1.5 rounded-lg border border-slate-200 bg-white px-3 py-1.5 text-xs font-medium text-slate-600 hover:bg-slate-50 disabled:opacity-50"
        >
          <RefreshCw className={`h-3.5 w-3.5 ${loading ? "animate-spin" : ""}`} />
          刷新
        </button>
      </div>

      {/* Global Notice */}
      {notice && (
        <div
          role={notice.kind === "error" ? "alert" : "status"}
          className={`flex items-center justify-between gap-3 rounded-lg border px-4 py-2.5 text-xs ${
            notice.kind === "error"
              ? "border-rose-200 bg-rose-50 text-rose-800"
              : "border-emerald-200 bg-emerald-50 text-emerald-800"
          }`}
        >
          <div className="flex items-center gap-2">
            {notice.kind === "error" ? (
              <AlertCircle className="h-4 w-4 shrink-0" />
            ) : (
              <CheckCircle2 className="h-4 w-4 shrink-0" />
            )}
            <span>{notice.text}</span>
          </div>
          <button
            type="button"
            aria-label="关闭通知"
            onClick={() => setNotice(null)}
            className="rounded p-0.5 opacity-70 hover:opacity-100"
          >
            <X className="h-3.5 w-3.5" />
          </button>
        </div>
      )}

      {/* Section 0: Optional Local Engines Status */}
      <section
        data-testid="optional-engines-section"
        className="overflow-hidden rounded-xl border border-slate-200 bg-white shadow-xs"
      >
        <div className="flex flex-wrap items-center justify-between gap-2 border-b border-slate-200 bg-slate-50/80 px-5 py-3.5">
          <div className="flex items-center gap-2">
            <Wrench className="h-4 w-4 text-blue-600" />
            <h2 className="text-sm font-semibold text-slate-900">可选本地引擎状态</h2>
          </div>
          <span className="text-[11px] text-slate-500">
            纯本地可选增强，未安装或未开启时自动降级，不影响离线审校与原版纸面
          </span>
        </div>

        <div className="grid gap-4 p-5 md:grid-cols-2">
          {/* LibreOffice 1:1 PDF Preview */}
          <div
            data-testid="engine-status-libreoffice"
            className="rounded-lg border border-slate-200 bg-slate-50/50 p-4"
          >
            <div className="flex flex-wrap items-center justify-between gap-2">
              <div className="flex items-center gap-2">
                <Printer className="h-4 w-4 text-slate-700" />
                <h3 className="text-xs font-semibold text-slate-900">
                  LibreOffice 1:1 打印预览
                </h3>
              </div>
              {runtimeStatus.libreoffice_available ? (
                <span className="inline-flex items-center gap-1 rounded-full border border-emerald-200 bg-emerald-50 px-2 py-0.5 text-[11px] font-medium text-emerald-700">
                  <CheckCircle2 className="h-3 w-3" />
                  已就绪
                </span>
              ) : (
                <span className="inline-flex items-center gap-1 rounded-full border border-slate-200 bg-white px-2 py-0.5 text-[11px] font-medium text-slate-600">
                  未安装（可选）
                </span>
              )}
            </div>

            {runtimeStatus.libreoffice_available ? (
              <div className="mt-2.5 space-y-1.5 text-xs text-slate-600">
                <p className="leading-5">
                  已启用工作台 <span className="font-medium text-slate-800">「1:1 打印版 (PDF)」</span>{" "}
                  视图，可将 <code className="rounded bg-slate-200/70 px-1 py-0.5 text-[11px]">.docx</code>{" "}
                  实时转换为与 Word 打印分页一致的 PDF 核对视图。
                </p>
                {runtimeStatus.libreoffice_version && (
                  <p className="font-mono text-[11px] text-slate-500">
                    检测到版本：{runtimeStatus.libreoffice_version}
                  </p>
                )}
              </div>
            ) : (
              <div className="mt-2.5 space-y-2 text-xs text-slate-600">
                <p className="leading-5">
                  未安装不影响「原版纸面」与「精简审校」视图正常使用；如需与 Word 打印完全一致的分页核对，请安装本机 LibreOffice 并确保{" "}
                  <code className="rounded bg-slate-200/70 px-1 py-0.5 text-[11px]">soffice</code>{" "}
                  在系统 PATH 中，或通过{" "}
                  <code className="rounded bg-slate-200/70 px-1 py-0.5 text-[11px]">WORKBENCH_LIBREOFFICE_BIN</code>{" "}
                  /{" "}
                  <code className="rounded bg-slate-200/70 px-1 py-0.5 text-[11px]">--libreoffice-bin</code>{" "}
                  指定路径（若此前禁用了预览，请移除{" "}
                  <code className="rounded bg-slate-200/70 px-1 py-0.5 text-[11px]">--no-libreoffice-preview</code>{" "}
                  或设置{" "}
                  <code className="rounded bg-slate-200/70 px-1 py-0.5 text-[11px]">WORKBENCH_ENABLE_LIBREOFFICE_PREVIEW=1</code>
                  ），重启服务即可自动启用。
                </p>
                <div className="rounded-md border border-slate-200 bg-white px-2.5 py-1.5 font-mono text-[11px] text-slate-500">
                  macOS: brew install --cask libreoffice · Linux: apt install libreoffice-writer
                </div>
              </div>
            )}
          </div>

          {/* Offline Homophone Model (MacBERT4CSC) */}
          <div
            data-testid="engine-status-csc"
            className="rounded-lg border border-slate-200 bg-slate-50/50 p-4"
          >
            <div className="flex flex-wrap items-center justify-between gap-2">
              <div className="flex items-center gap-2">
                <Sparkles className="h-4 w-4 text-indigo-600" />
                <h3 className="text-xs font-semibold text-slate-900">
                  离线谐音模型 (MacBERT4CSC)
                </h3>
              </div>
              {runtimeStatus.csc_enabled && runtimeStatus.csc_model_ready ? (
                <span className="inline-flex items-center gap-1 rounded-full border border-emerald-200 bg-emerald-50 px-2 py-0.5 text-[11px] font-medium text-emerald-700">
                  <CheckCircle2 className="h-3 w-3" />
                  已启用并就绪
                </span>
              ) : runtimeStatus.csc_enabled && !runtimeStatus.csc_model_ready ? (
                <span className="inline-flex items-center gap-1 rounded-full border border-amber-200 bg-amber-50 px-2 py-0.5 text-[11px] font-medium text-amber-800">
                  <AlertCircle className="h-3 w-3" />
                  已启用 · 模型未就绪
                </span>
              ) : runtimeStatus.csc_model_ready ? (
                <span className="inline-flex items-center gap-1 rounded-full border border-blue-200 bg-blue-50 px-2 py-0.5 text-[11px] font-medium text-blue-700">
                  模型已下载 · 未开启
                </span>
              ) : (
                <span className="inline-flex items-center gap-1 rounded-full border border-slate-200 bg-white px-2 py-0.5 text-[11px] font-medium text-slate-600">
                  未启用（可选）
                </span>
              )}
            </div>

            {runtimeStatus.csc_enabled && runtimeStatus.csc_model_ready ? (
              <div className="mt-2.5 space-y-1.5 text-xs text-slate-600">
                <p className="leading-5">
                  本地离线中文拼写纠错模型已激活，可在纯离线模式下深度识别同音/近音错别字且零数据外发。
                </p>
                {runtimeStatus.csc_model_dir && (
                  <p className="truncate font-mono text-[11px] text-slate-500">
                    模型目录：{runtimeStatus.csc_model_dir}
                  </p>
                )}
              </div>
            ) : runtimeStatus.csc_enabled && !runtimeStatus.csc_model_ready ? (
              <div className="mt-2.5 space-y-1.5 text-xs text-amber-900">
                <p className="leading-5">
                  已启用 CSC 开关，但未在模型目录检测到可用 ONNX 权重，当前已自动回退至词库 + 拼音规则层。可运行{" "}
                  <code className="rounded bg-amber-100/90 px-1 py-0.5 text-[11px]">python3 scripts/prepare_csc_model.py</code>{" "}
                  准备权重，或通过{" "}
                  <code className="rounded bg-amber-100/90 px-1 py-0.5 text-[11px]">WORKBENCH_CSC_MODEL_DIR</code>{" "}
                  /{" "}
                  <code className="rounded bg-amber-100/90 px-1 py-0.5 text-[11px]">--csc-model-dir</code>{" "}
                  指定模型目录后重启服务。
                </p>
                {runtimeStatus.csc_model_dir && (
                  <p className="truncate font-mono text-[11px] text-amber-800">
                    当前目录：{runtimeStatus.csc_model_dir}
                  </p>
                )}
              </div>
            ) : runtimeStatus.csc_model_ready ? (
              <div className="mt-2.5 space-y-1.5 text-xs text-slate-600">
                <p className="leading-5">
                  已检测到本地 MacBERT4CSC 权重，但当前已禁用 CSC 引擎。重启服务时移除{" "}
                  <code className="rounded bg-slate-200/70 px-1 py-0.5 text-[11px]">--disable-csc</code>{" "}
                  （或设置环境变量{" "}
                  <code className="rounded bg-slate-200/70 px-1 py-0.5 text-[11px]">WORKBENCH_CSC_ENABLED=1</code>
                  ）即可启用。
                </p>
                {runtimeStatus.csc_model_dir && (
                  <p className="truncate font-mono text-[11px] text-slate-500">
                    模型目录：{runtimeStatus.csc_model_dir}
                  </p>
                )}
              </div>
            ) : (
              <div className="mt-2.5 space-y-2 text-xs text-slate-600">
                <p className="leading-5">
                  未启用不影响内置专业词库、拼音谐音索引与硬规范毫秒级审校；如需更高召回的纯离线语义谐音检错，请先运行{" "}
                  <code className="rounded bg-slate-200/70 px-1 py-0.5 text-[11px]">python3 scripts/prepare_csc_model.py</code>{" "}
                  准备本地 MacBERT4CSC ONNX 模型并通过{" "}
                  <code className="rounded bg-slate-200/70 px-1 py-0.5 text-[11px]">WORKBENCH_CSC_MODEL_DIR</code>{" "}
                  /{" "}
                  <code className="rounded bg-slate-200/70 px-1 py-0.5 text-[11px]">--csc-model-dir</code>{" "}
                  指定目录，启动时确保移除{" "}
                  <code className="rounded bg-slate-200/70 px-1 py-0.5 text-[11px]">--disable-csc</code>{" "}
                  （或设置{" "}
                  <code className="rounded bg-slate-200/70 px-1 py-0.5 text-[11px]">WORKBENCH_CSC_ENABLED=1</code>
                  ）。
                </p>
                <div className="rounded-md border border-slate-200 bg-white px-2.5 py-1.5 font-mono text-[11px] text-slate-500">
                  python -m app --csc-model-dir /path/to/macbert4csc
                </div>
              </div>
            )}
          </div>
        </div>
      </section>

      {/* Section 1: OpenAI v1 LLM Endpoints */}
      <section className="overflow-hidden rounded-xl border border-slate-200 bg-white shadow-xs">
        <div className="flex flex-wrap items-center justify-between gap-2 border-b border-slate-200 bg-slate-50/80 px-5 py-3.5">
          <div className="flex items-center gap-2">
            <Cpu className="h-4 w-4 text-blue-600" />
            <h2 className="text-sm font-semibold text-slate-900">
              OpenAI v1 大模型端点配置 ({endpoints.length})
            </h2>
          </div>

          <button
            type="button"
            onClick={handleApplyOllamaPreset}
            className="inline-flex items-center gap-1.5 rounded-lg border border-blue-200 bg-blue-50/80 px-3 py-1.5 text-xs font-medium text-blue-700 hover:bg-blue-100"
          >
            <PlugZap className="h-3.5 w-3.5" />
            填充本地 Ollama
          </button>
        </div>

        <div className="space-y-5 p-5">
          {/* Runtime Security Policy Banner */}
          {runtimeStatus.offline_only && (
            <div className="flex items-center gap-2.5 rounded-lg border border-emerald-200 bg-emerald-50/80 px-4 py-2.5 text-xs text-emerald-800">
              <Lock className="h-4 w-4 shrink-0 text-emerald-700" />
              <span>
                当前服务已开启 <strong>--offline-only 纯离线硬锁</strong>
                ：允许维护端点配置，但已彻底禁用“测试连通性”与任何大模型外发请求。
              </span>
            </div>
          )}

          {!runtimeStatus.offline_only && runtimeStatus.lan_llm_only && (
            <div className="flex items-center gap-2.5 rounded-lg border border-amber-200 bg-amber-50/80 px-4 py-2.5 text-xs text-amber-800">
              <ShieldCheck className="h-4 w-4 shrink-0 text-amber-700" />
              <span>
                当前服务已开启 <strong>--lan-llm-only 仅本机/内网大模型策略</strong>
                ：连通性测试与审校仅允许访问本机回环或私有内网地址。
              </span>
            </div>
          )}

          {/* Add / Edit Form */}
          <form
            onSubmit={(e) => void handleSaveEndpoint(e)}
            className="space-y-3 rounded-lg border border-slate-200 bg-slate-50/70 p-4"
          >
            <div className="flex items-center justify-between">
              <h3 className="text-xs font-semibold text-slate-700">
                {editingEndpointId ? "编辑大模型端点" : "新增大模型端点"}
              </h3>
              {editingEndpointId && (
                <button
                  type="button"
                  onClick={resetEndpointForm}
                  className="text-xs text-slate-500 hover:text-slate-800"
                >
                  取消编辑
                </button>
              )}
            </div>

            <div className="grid gap-3 md:grid-cols-3">
              <label className="block text-xs text-slate-700">
                <span className="mb-1 block font-medium">端点名称</span>
                <input
                  type="text"
                  aria-label="端点名称"
                  value={epName}
                  onChange={(e) => setEpName(e.target.value)}
                  placeholder="如：本地 Ollama / 内网 DeepSeek"
                  className="w-full rounded-lg border border-slate-300 bg-white px-2.5 py-1.5 text-xs text-slate-900 focus:border-blue-500 focus:outline-none"
                />
              </label>

              <label className="block text-xs text-slate-700">
                <span className="mb-1 block font-medium">Base URL</span>
                <input
                  type="text"
                  aria-label="Base URL"
                  value={epBaseUrl}
                  onChange={(e) => setEpBaseUrl(e.target.value)}
                  placeholder="http://127.0.0.1:11434/v1"
                  className="w-full rounded-lg border border-slate-300 bg-white px-2.5 py-1.5 font-mono text-xs text-slate-900 focus:border-blue-500 focus:outline-none"
                />
              </label>

              <label className="block text-xs text-slate-700">
                <span className="mb-1 block font-medium">模型名称</span>
                <input
                  type="text"
                  aria-label="模型名称"
                  value={epModel}
                  onChange={(e) => setEpModel(e.target.value)}
                  placeholder="如：qwen2.5:7b / deepseek-chat"
                  className="w-full rounded-lg border border-slate-300 bg-white px-2.5 py-1.5 font-mono text-xs text-slate-900 focus:border-blue-500 focus:outline-none"
                />
              </label>
            </div>

            <div className="grid gap-3 md:grid-cols-5">
              <label className="block text-xs text-slate-700 md:col-span-2">
                <span className="mb-1 flex items-center gap-1 font-medium">
                  <KeyRound className="h-3 w-3 text-slate-400" />
                  API Key
                  {editingEndpointId && editingEndpointMaskedKey && (
                    <span className="font-mono text-[10px] font-normal text-slate-400">
                      (当前：{editingEndpointMaskedKey})
                    </span>
                  )}
                </span>
                <input
                  type="password"
                  aria-label="API Key"
                  autoComplete="off"
                  value={epApiKey}
                  disabled={epClearApiKey}
                  onChange={(e) => setEpApiKey(e.target.value)}
                  placeholder={
                    editingEndpointId
                      ? "留空则保留原已加密密钥"
                      : "本地 Ollama 可留空"
                  }
                  className="w-full rounded-lg border border-slate-300 bg-white px-2.5 py-1.5 font-mono text-xs text-slate-900 focus:border-blue-500 focus:outline-none disabled:bg-slate-100"
                />
              </label>

              <label className="block text-xs text-slate-700">
                <span className="mb-1 block font-medium">Temperature</span>
                <input
                  type="number"
                  aria-label="Temperature"
                  step="0.05"
                  min={0}
                  max={2}
                  value={epTemperature}
                  onChange={(e) => setEpTemperature(Number(e.target.value))}
                  className="w-full rounded-lg border border-slate-300 bg-white px-2.5 py-1.5 font-mono text-xs text-slate-900 focus:border-blue-500 focus:outline-none"
                />
              </label>

              <label className="block text-xs text-slate-700">
                <span className="mb-1 block font-medium">分块字数 / 并发</span>
                <div className="flex items-center gap-1.5">
                  <input
                    type="number"
                    aria-label="分块最大字符数"
                    min={500}
                    max={20000}
                    value={epMaxChunkChars}
                    onChange={(e) => setEpMaxChunkChars(Number(e.target.value))}
                    className="w-full rounded-lg border border-slate-300 bg-white px-2 py-1.5 font-mono text-xs text-slate-900 focus:border-blue-500 focus:outline-none"
                  />
                  <input
                    type="number"
                    aria-label="并发请求数"
                    min={1}
                    max={16}
                    value={epConcurrency}
                    onChange={(e) => setEpConcurrency(Number(e.target.value))}
                    className="w-16 rounded-lg border border-slate-300 bg-white px-2 py-1.5 font-mono text-xs text-slate-900 focus:border-blue-500 focus:outline-none"
                  />
                </div>
              </label>

              <label className="block text-xs text-slate-700">
                <span className="mb-1 block font-medium">超时 (秒)</span>
                <input
                  type="number"
                  aria-label="超时秒数"
                  min={5}
                  max={600}
                  value={epTimeoutSec}
                  onChange={(e) => setEpTimeoutSec(Number(e.target.value))}
                  className="w-full rounded-lg border border-slate-300 bg-white px-2.5 py-1.5 font-mono text-xs text-slate-900 focus:border-blue-500 focus:outline-none"
                />
              </label>
            </div>

            <div className="flex flex-wrap items-center justify-between gap-3 pt-1">
              <div className="flex flex-wrap items-center gap-4 text-xs text-slate-600">
                <label className="inline-flex cursor-pointer items-center gap-1.5">
                  <input
                    type="checkbox"
                    checked={epIsDefault}
                    onChange={(e) => setEpIsDefault(e.target.checked)}
                    className="rounded border-slate-300 text-blue-600"
                  />
                  设为默认端点
                </label>

                {editingEndpointId && editingEndpointMaskedKey && (
                  <label className="inline-flex cursor-pointer items-center gap-1.5 text-rose-600">
                    <input
                      type="checkbox"
                      checked={epClearApiKey}
                      onChange={(e) => {
                        setEpClearApiKey(e.target.checked);
                        if (e.target.checked) setEpApiKey("");
                      }}
                      className="rounded border-slate-300 text-rose-600"
                    />
                    清空已保存的 API Key
                  </label>
                )}
              </div>

              <button
                type="submit"
                disabled={savingEndpoint}
                className="inline-flex items-center gap-1.5 rounded-lg bg-blue-600 px-4 py-1.5 text-xs font-medium text-white hover:bg-blue-700 disabled:opacity-50"
              >
                {savingEndpoint ? (
                  <Loader2 className="h-3.5 w-3.5 animate-spin" />
                ) : (
                  <Plus className="h-3.5 w-3.5" />
                )}
                {editingEndpointId ? "保存修改" : "新增端点"}
              </button>
            </div>
          </form>

          {/* Configured Endpoints List */}
          {endpoints.length === 0 ? (
            <div className="rounded-lg border border-dashed border-slate-200 px-4 py-8 text-center text-xs text-slate-400">
              尚未配置大模型端点。可点击右上角“填充本地 Ollama”快速接入本机模型，或纯离线使用。
            </div>
          ) : (
            <div className="space-y-3">
              {endpoints.map((ep) => {
                const testState = testResults[ep.id];
                const isTesting = testingEndpointId === ep.id;
                return (
                  <div
                    key={ep.id}
                    className="rounded-lg border border-slate-200 bg-white p-4 transition-colors hover:border-slate-300"
                  >
                    <div className="flex flex-wrap items-start justify-between gap-3">
                      <div className="space-y-1">
                        <div className="flex flex-wrap items-center gap-2">
                          <h3 className="text-sm font-semibold text-slate-900">{ep.name}</h3>
                          {ep.is_default && (
                            <span className="inline-flex items-center gap-1 rounded-full bg-blue-50 px-2 py-0.5 text-[11px] font-medium text-blue-700">
                              <Star className="h-3 w-3 fill-blue-600 text-blue-600" />
                              默认端点
                            </span>
                          )}
                          <span className="rounded bg-slate-100 px-2 py-0.5 font-mono text-[11px] text-slate-700">
                            {ep.model}
                          </span>
                        </div>

                        <div className="flex flex-wrap items-center gap-x-4 gap-y-1 text-xs text-slate-500">
                          <span className="font-mono text-slate-600">{ep.base_url}</span>
                          <span className="inline-flex items-center gap-1">
                            <KeyRound className="h-3 w-3 text-slate-400" />
                            <span>API Key：</span>
                            <code className="rounded bg-slate-100 px-1.5 py-0.5 text-[11px] text-slate-700">
                              {ep.api_key_masked || "未配置"}
                            </code>
                          </span>
                        </div>

                        <div className="flex flex-wrap items-center gap-3 text-[11px] text-slate-400">
                          <span>temp={ep.temperature}</span>
                          <span>分块={ep.max_chunk_chars} 字</span>
                          <span>并发={ep.concurrency}</span>
                          <span>超时={ep.timeout_sec}s</span>
                        </div>
                      </div>

                      <div className="flex flex-wrap items-center gap-1.5">
                        <button
                          type="button"
                          disabled={runtimeStatus.offline_only || isTesting}
                          title={
                            runtimeStatus.offline_only
                              ? "纯离线硬锁模式 (--offline-only) 已禁止测试连通性"
                              : "发送最小探测请求验证连通性"
                          }
                          onClick={() => void handleTestEndpoint(ep)}
                          className="inline-flex items-center gap-1 rounded-lg border border-slate-300 bg-white px-2.5 py-1.5 text-xs font-medium text-slate-700 hover:bg-slate-50 disabled:cursor-not-allowed disabled:bg-slate-100 disabled:text-slate-400"
                        >
                          {runtimeStatus.offline_only ? (
                            <Lock className="h-3.5 w-3.5" />
                          ) : isTesting ? (
                            <Loader2 className="h-3.5 w-3.5 animate-spin text-blue-600" />
                          ) : (
                            <PlugZap className="h-3.5 w-3.5 text-blue-600" />
                          )}
                          测试连通性
                        </button>

                        {!ep.is_default && (
                          <button
                            type="button"
                            onClick={() => void handleSetDefaultEndpoint(ep)}
                            className="rounded-lg border border-slate-200 bg-white px-2.5 py-1.5 text-xs font-medium text-slate-600 hover:bg-slate-50"
                          >
                            设为默认
                          </button>
                        )}

                        <button
                          type="button"
                          aria-label="编辑端点"
                          onClick={() => handleStartEditEndpoint(ep)}
                          className="inline-flex items-center gap-1 rounded-lg border border-slate-200 bg-white px-2.5 py-1.5 text-xs font-medium text-slate-600 hover:bg-slate-50"
                        >
                          <Pencil className="h-3 w-3" />
                          编辑
                        </button>

                        <button
                          type="button"
                          onClick={() => void handleDeleteEndpoint(ep)}
                          className="inline-flex items-center gap-1 rounded-lg border border-rose-200 bg-rose-50/60 px-2.5 py-1.5 text-xs font-medium text-rose-700 hover:bg-rose-100"
                        >
                          <Trash2 className="h-3 w-3" />
                          删除
                        </button>
                      </div>
                    </div>

                    {testState && (
                      <div
                        className={`mt-3 rounded-lg border px-3 py-2 text-xs ${
                          testState.ok
                            ? "border-emerald-200 bg-emerald-50/70 text-emerald-800"
                            : "border-rose-200 bg-rose-50/70 text-rose-800"
                        }`}
                      >
                        {testState.ok ? (
                          <div className="flex flex-wrap items-center justify-between gap-2">
                            <span className="font-medium">
                              连通成功 · 耗时 {"latency_ms" in testState ? `${testState.latency_ms} ms` : "-"}
                            </span>
                            {"reply_preview" in testState && testState.reply_preview && (
                              <span className="font-mono text-[11px] text-emerald-700">
                                响应预览：{testState.reply_preview}
                              </span>
                            )}
                          </div>
                        ) : (
                          <span>连通测试失败：{testState.error || "未知错误"}</span>
                        )}
                      </div>
                    )}
                  </div>
                );
              })}
            </div>
          )}
        </div>
      </section>

      {/* Section 2: Historical Review Sessions */}
      <section className="overflow-hidden rounded-xl border border-slate-200 bg-white shadow-xs">
        <div className="flex flex-wrap items-center justify-between gap-3 border-b border-slate-200 bg-slate-50/80 px-5 py-3.5">
          <div className="flex items-center gap-2">
            <History className="h-4 w-4 text-blue-600" />
            <h2 className="text-sm font-semibold text-slate-900">
              审校历史会话 ({sessions.length})
            </h2>
          </div>

          <div className="relative">
            <Search className="pointer-events-none absolute top-1/2 left-2.5 h-3.5 w-3.5 -translate-y-1/2 text-slate-400" />
            <input
              type="text"
              aria-label="搜索历史会话"
              value={sessionQuery}
              onChange={(e) => setSessionQuery(e.target.value)}
              placeholder="按文件名筛选历史记录..."
              className="w-56 rounded-lg border border-slate-300 bg-white py-1.5 pr-2.5 pl-8 text-xs text-slate-800 focus:border-blue-500 focus:outline-none"
            />
          </div>
        </div>

        <div className="overflow-x-auto">
          <table className="w-full border-collapse text-left text-xs">
            <thead className="bg-slate-50 text-slate-600">
              <tr>
                <th className="border-b border-slate-200 px-4 py-2.5 font-medium">报告文件</th>
                <th className="whitespace-nowrap border-b border-slate-200 px-3 py-2.5 font-medium">格式 / 模式</th>
                <th className="whitespace-nowrap border-b border-slate-200 px-3 py-2.5 font-medium">状态</th>
                <th className="whitespace-nowrap border-b border-slate-200 px-3 py-2.5 font-medium">段落 / 问题统计</th>
                <th className="whitespace-nowrap border-b border-slate-200 px-3 py-2.5 font-medium">更新时间</th>
                <th className="whitespace-nowrap border-b border-slate-200 px-4 py-2.5 text-right font-medium">操作与快捷导出</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-slate-100">
              {filteredSessions.length === 0 ? (
                <tr>
                  <td colSpan={6} className="px-4 py-10 text-center text-slate-400">
                    暂无历史审校会话，请前往“检验工作台”上传技术报告。
                  </td>
                </tr>
              ) : (
                filteredSessions.map((sess) => {
                  const statusMeta = SESSION_STATUS_META[sess.status] ?? {
                    label: sess.status,
                    badgeClass: "bg-slate-100 text-slate-600",
                  };
                  const isDocx = sess.file_format === "docx";
                  const isText = sess.file_format === "md" || sess.file_format === "txt";
                  return (
                    <tr
                      key={sess.id}
                      data-testid={`history-session-${sess.id}`}
                      className="hover:bg-slate-50/70"
                    >
                      <td className="px-4 py-3">
                        <div className="font-medium text-slate-900">{sess.filename}</div>
                        <div className="mt-0.5 font-mono text-[10px] text-slate-400">
                          {sess.id}
                        </div>
                      </td>
                      <td className="whitespace-nowrap px-3 py-3">
                        <span className="mr-1.5 inline-flex items-center whitespace-nowrap rounded bg-slate-100 px-1.5 py-0.5 font-mono text-[10px] font-semibold uppercase text-slate-700">
                          {sess.file_format}
                        </span>
                        <span className="whitespace-nowrap text-[11px] text-slate-500">
                          {sess.mode === "hybrid" ? "离线+大模型" : "纯离线"}
                        </span>
                      </td>
                      <td className="whitespace-nowrap px-3 py-3">
                        <span
                          className={`inline-flex items-center whitespace-nowrap rounded-full px-2 py-0.5 text-[11px] font-medium ${statusMeta.badgeClass}`}
                        >
                          {statusMeta.label}
                        </span>
                      </td>
                      <td className="whitespace-nowrap px-3 py-3 text-slate-600">
                        <span>{sess.block_count} 段</span>
                        <span className="mx-1.5 text-slate-300">|</span>
                        <span>共 {sess.issue_count} 题</span>
                        <span className="mx-1.5 text-slate-300">|</span>
                        <span
                          className={
                            sess.pending_issue_count > 0
                              ? "font-medium text-amber-700"
                              : "text-emerald-700"
                          }
                        >
                          待处理 {sess.pending_issue_count}
                        </span>
                      </td>
                      <td className="whitespace-nowrap px-3 py-3 text-slate-500">
                        {formatDateTime(sess.updated_at)}
                      </td>
                      <td className="px-4 py-3">
                        <div className="flex flex-wrap items-center justify-end gap-1.5">
                          <button
                            type="button"
                            onClick={() => onOpenSession(sess.id)}
                            className="inline-flex items-center gap-1 rounded-lg bg-blue-600 px-2.5 py-1 text-xs font-medium text-white hover:bg-blue-700"
                          >
                            <ExternalLink className="h-3 w-3" />
                            打开继续审校
                          </button>

                          {isDocx && (
                            <>
                              <button
                                type="button"
                                disabled={exportingKey === `${sess.id}:modified_docx`}
                                onClick={() => void handleQuickExport(sess, "modified_docx")}
                                className="inline-flex items-center gap-1 rounded border border-slate-200 bg-white px-2 py-1 text-[11px] font-medium text-slate-700 hover:bg-slate-50 disabled:opacity-50"
                              >
                                <Download className="h-3 w-3" />
                                修改版 .docx
                              </button>
                              <button
                                type="button"
                                disabled={exportingKey === `${sess.id}:commented_edited_docx`}
                                onClick={() =>
                                  void handleQuickExport(sess, "commented_edited_docx")
                                }
                                className="inline-flex items-center gap-1 rounded border border-slate-200 bg-white px-2 py-1 text-[11px] font-medium text-slate-700 hover:bg-slate-50 disabled:opacity-50"
                              >
                                <Download className="h-3 w-3" />
                                带批注 .docx
                              </button>
                            </>
                          )}

                          {isText && (
                            <button
                              type="button"
                              disabled={exportingKey === `${sess.id}:modified_text`}
                              onClick={() => void handleQuickExport(sess, "modified_text")}
                              className="inline-flex items-center gap-1 rounded border border-slate-200 bg-white px-2 py-1 text-[11px] font-medium text-slate-700 hover:bg-slate-50 disabled:opacity-50"
                            >
                              <Download className="h-3 w-3" />
                              修改版文本
                            </button>
                          )}

                          <button
                            type="button"
                            disabled={exportingKey === `${sess.id}:summary_xlsx`}
                            onClick={() => void handleQuickExport(sess, "summary_xlsx")}
                            className="inline-flex items-center gap-1 rounded border border-slate-200 bg-slate-50 px-2 py-1 text-[11px] font-medium text-slate-700 hover:bg-slate-100 disabled:opacity-50"
                          >
                            <Download className="h-3 w-3" />
                            意见表 .xlsx
                          </button>

                          <button
                            type="button"
                            disabled={exportingKey === `${sess.id}:summary_md`}
                            onClick={() => void handleQuickExport(sess, "summary_md")}
                            className="inline-flex items-center gap-1 rounded border border-slate-200 bg-slate-50 px-2 py-1 text-[11px] font-medium text-slate-700 hover:bg-slate-100 disabled:opacity-50"
                          >
                            <Download className="h-3 w-3" />
                            意见表 .md
                          </button>
                        </div>
                      </td>
                    </tr>
                  );
                })
              )}
            </tbody>
          </table>
        </div>
      </section>
    </div>
  );
}
