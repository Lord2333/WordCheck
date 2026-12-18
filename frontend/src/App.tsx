import {
  AlertTriangle,
  BookOpenCheck,
  Database,
  FileSearch,
  Lock,
  RefreshCw,
  Settings2,
  Shield,
  ShieldCheck,
  SlidersHorizontal,
} from "lucide-react";
import { useCallback, useEffect, useRef, useState } from "react";
import { ApiError, apiClient } from "./api/client";
import type { RuntimeStatus } from "./api/types";
import { CorpusLexiconPage } from "./pages/CorpusLexiconPage";
import { ProfilesDesensitizePage } from "./pages/ProfilesDesensitizePage";
import { SettingsHistoryPage } from "./pages/SettingsHistoryPage";
import { WorkbenchPage } from "./pages/WorkbenchPage";

type AppView = "workbench" | "corpus" | "profiles" | "settings";

// Fail-closed default until /api/v1/health confirms runtime policy.
const FAIL_CLOSED_RUNTIME_STATUS: RuntimeStatus = {
  status: "unknown",
  version: "1.1.1",
  offline_only: true,
  lan_llm_only: false,
  max_upload_bytes: 20 * 1024 * 1024,
  libreoffice_available: false,
  libreoffice_version: null,
  csc_enabled: false,
  csc_model_ready: false,
  csc_model_dir: null,
};

function formatHealthError(err: unknown): string {
  if (err instanceof ApiError) {
    return err.detail;
  }
  if (err instanceof Error) {
    return err.message;
  }
  return "无法连接到本地审校服务";
}

export function App() {
  const [activeView, setActiveView] = useState<AppView>("workbench");
  const [activeSessionId, setActiveSessionId] = useState<string | null>(null);

  const [runtimeStatus, setRuntimeStatus] = useState<RuntimeStatus>(
    FAIL_CLOSED_RUNTIME_STATUS
  );
  const [healthLoading, setHealthLoading] = useState(true);
  const [healthError, setHealthError] = useState<string | null>(null);
  const [workbenchRecoveryKey, setWorkbenchRecoveryKey] = useState(0);
  const mountedRef = useRef(true);
  const healthSeqRef = useRef(0);
  const hadHealthErrorRef = useRef(false);

  const fetchHealth = useCallback(async () => {
    const seq = ++healthSeqRef.current;
    setHealthLoading(true);
    setHealthError(null);
    try {
      const status = await apiClient.getHealth();
      if (!mountedRef.current || seq !== healthSeqRef.current) return;
      setRuntimeStatus(status);
      if (hadHealthErrorRef.current) {
        hadHealthErrorRef.current = false;
        setWorkbenchRecoveryKey((prev) => prev + 1);
      }
    } catch (err) {
      if (!mountedRef.current || seq !== healthSeqRef.current) return;
      // Stay fail-closed on health failure so hybrid mode cannot unlock without verified server state.
      hadHealthErrorRef.current = true;
      setRuntimeStatus(FAIL_CLOSED_RUNTIME_STATUS);
      setHealthError(formatHealthError(err));
    } finally {
      if (mountedRef.current && seq === healthSeqRef.current) {
        setHealthLoading(false);
      }
    }
  }, []);

  useEffect(() => {
    mountedRef.current = true;
    void fetchHealth();
    return () => {
      mountedRef.current = false;
    };
  }, [fetchHealth]);

  const handleOpenSessionFromHistory = useCallback((sessionId: string) => {
    setActiveSessionId(sessionId);
    setActiveView("workbench");
  }, []);

  const navItems: Array<{ id: AppView; label: string; icon: typeof FileSearch }> = [
    { id: "workbench", label: "检验工作台", icon: FileSearch },
    { id: "corpus", label: "历史语料与词库", icon: Database },
    { id: "profiles", label: "规则包与脱敏", icon: SlidersHorizontal },
    { id: "settings", label: "模型与历史记录", icon: Settings2 },
  ];

  return (
    <div className="flex h-screen flex-col overflow-hidden bg-[#f3f5f8] text-slate-900">
      {/* Top Application Navigation Shell */}
      <header className="shrink-0 border-b border-slate-200 bg-white shadow-[0_1px_2px_rgba(15,23,42,0.03)]">
        <div className="flex flex-wrap items-center justify-between gap-3 px-4 py-2.5 sm:px-5">
          {/* Brand + Version */}
          <div className="flex items-center gap-2.5">
            <div className="flex h-8 w-8 items-center justify-center rounded-lg bg-slate-900 text-white">
              <BookOpenCheck className="h-4 w-4" />
            </div>
            <div className="flex items-center gap-2">
              <span className="text-sm font-semibold tracking-tight text-slate-900">
                技术报告检验工作台
              </span>
              <span className="rounded-md bg-slate-100 px-1.5 py-0.5 font-mono text-[11px] font-medium text-slate-600">
                v{runtimeStatus.version || "1.1.1"}
              </span>
            </div>
          </div>

          {/* 4-View Navigation Tabs */}
          <nav
            role="tablist"
            aria-label="主导航视图"
            className="flex flex-wrap items-center gap-1 rounded-lg bg-slate-100/90 p-1"
          >
            {navItems.map((item) => {
              const Icon = item.icon;
              const selected = activeView === item.id;
              return (
                <button
                  key={item.id}
                  type="button"
                  role="tab"
                  aria-selected={selected}
                  onClick={() => setActiveView(item.id)}
                  className={`inline-flex items-center gap-1.5 rounded-md px-3 py-1.5 text-xs font-medium transition-colors ${
                    selected
                      ? "bg-white text-slate-900 shadow-xs"
                      : "text-slate-600 hover:bg-white/60 hover:text-slate-900"
                  }`}
                >
                  <Icon
                    className={`h-3.5 w-3.5 ${
                      selected ? "text-blue-600" : "text-slate-500"
                    }`}
                  />
                  <span>{item.label}</span>
                </button>
              );
            })}
          </nav>

          {/* Global Security Policy Badge */}
          <div className="flex items-center gap-2">
            {healthError ? (
              <span
                data-testid="security-policy-badge"
                className="inline-flex items-center gap-1.5 rounded-full border border-rose-200 bg-rose-50 px-2.5 py-1 text-[11px] font-medium text-rose-700"
              >
                <Lock className="h-3 w-3" />
                服务未连接 · 离线保护
              </span>
            ) : healthLoading ? (
              <span
                data-testid="security-policy-badge"
                className="inline-flex items-center gap-1.5 rounded-full border border-slate-200 bg-slate-50 px-2.5 py-1 text-[11px] font-medium text-slate-600"
              >
                <Lock className="h-3 w-3" />
                安全策略检测中
              </span>
            ) : runtimeStatus.offline_only ? (
              <span
                data-testid="security-policy-badge"
                title="已开启服务级 --offline-only 纯离线硬锁，禁止任何大模型外发请求"
                className="inline-flex items-center gap-1.5 rounded-full border border-emerald-200 bg-emerald-50 px-2.5 py-1 text-[11px] font-semibold text-emerald-800"
              >
                <Lock className="h-3 w-3" />
                纯离线硬锁
              </span>
            ) : runtimeStatus.lan_llm_only ? (
              <span
                data-testid="security-policy-badge"
                title="已开启 --lan-llm-only 策略，大模型请求仅允许发往本机或内网地址"
                className="inline-flex items-center gap-1.5 rounded-full border border-amber-200 bg-amber-50 px-2.5 py-1 text-[11px] font-semibold text-amber-800"
              >
                <ShieldCheck className="h-3 w-3" />
                仅本机/内网大模型
              </span>
            ) : (
              <span
                data-testid="security-policy-badge"
                title="默认纯离线审校，按需在会话内启用本地脱敏大模型辅助"
                className="inline-flex items-center gap-1.5 rounded-full border border-slate-200 bg-slate-50 px-2.5 py-1 text-[11px] font-medium text-slate-700"
              >
                <Shield className="h-3 w-3 text-blue-600" />
                离线优先 · 可选大模型
              </span>
            )}
          </div>
        </div>

        {/* Fail-closed Health Error Banner */}
        {healthError && (
          <div
            role="alert"
            className="flex flex-wrap items-center justify-between gap-2 border-t border-rose-200 bg-rose-50 px-5 py-2 text-xs text-rose-800"
          >
            <div className="flex items-center gap-2">
              <AlertTriangle className="h-4 w-4 shrink-0 text-rose-600" />
              <span>
                运行态安全策略探测失败（{healthError}），已自动保持纯离线硬锁保护，禁止大模型外发请求。
              </span>
            </div>
            <button
              type="button"
              onClick={() => void fetchHealth()}
              disabled={healthLoading}
              className="inline-flex items-center gap-1 rounded-md border border-rose-300 bg-white px-2.5 py-1 text-xs font-medium text-rose-700 hover:bg-rose-100 disabled:opacity-50"
            >
              <RefreshCw className={`h-3 w-3 ${healthLoading ? "animate-spin" : ""}`} />
              重试连接
            </button>
          </div>
        )}
      </header>

      {/* Main Content Area */}
      <main
        className={`min-h-0 flex-1 ${
          activeView === "workbench"
            ? "overflow-hidden"
            : "workbench-scroll overflow-y-auto"
        }`}
      >
        {activeView === "workbench" && (
          <WorkbenchPage
            key={workbenchRecoveryKey}
            runtimeStatus={runtimeStatus}
            activeSessionId={activeSessionId}
            onSessionChange={setActiveSessionId}
          />
        )}
        {activeView === "corpus" && <CorpusLexiconPage />}
        {activeView === "profiles" && <ProfilesDesensitizePage />}
        {activeView === "settings" && (
          <SettingsHistoryPage
            runtimeStatus={runtimeStatus}
            onOpenSession={handleOpenSessionFromHistory}
          />
        )}
      </main>
    </div>
  );
}

export default App;
