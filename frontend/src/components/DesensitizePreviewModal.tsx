import { RefreshCw, ShieldCheck, X } from "lucide-react";
import { useState } from "react";
import type { DesensitizePreviewResponse } from "../api/types";

export interface DesensitizePreviewModalProps {
  isOpen: boolean;
  loading: boolean;
  error: string | null;
  preview: DesensitizePreviewResponse | null;
  onClose: () => void;
  onRefresh: () => void;
}

function renderMaskedLine(text: string) {
  const parts = text.split(/(\[\[[^\[\]\r\n]+\]\])/g);
  return parts.map((part, idx) => {
    if (/^\[\[[^\[\]\r\n]+\]\]$/.test(part)) {
      return (
        <span
          key={idx}
          className="mx-0.5 inline-block rounded bg-indigo-100 px-1.5 py-0.5 font-mono text-xs font-semibold text-indigo-800"
        >
          {part}
        </span>
      );
    }
    return <span key={idx}>{part}</span>;
  });
}

export function DesensitizePreviewModal({
  isOpen,
  loading,
  error,
  preview,
  onClose,
  onRefresh,
}: DesensitizePreviewModalProps) {
  const [onlyChanged, setOnlyChanged] = useState(true);

  if (!isOpen) {
    return null;
  }

  const visibleItems = preview
    ? onlyChanged
      ? preview.items.filter((item) => item.changed)
      : preview.items
    : [];

  return (
    <div
      className="fixed inset-0 z-50 flex items-center justify-center bg-slate-900/45 p-4 backdrop-blur-[1px]"
      role="dialog"
      aria-modal="true"
      aria-label="脱敏预览"
    >
      <div className="flex max-h-[85vh] w-full max-w-4xl flex-col overflow-hidden rounded-xl border border-slate-200 bg-white shadow-2xl">
        {/* Header */}
        <div className="flex items-center justify-between border-b border-slate-200 bg-slate-50/80 px-5 py-3.5">
          <div className="flex items-center gap-2.5">
            <ShieldCheck className="h-5 w-5 text-indigo-600" />
            <div>
              <h2 className="text-base font-semibold text-slate-900">发送前脱敏预览</h2>
              <p className="text-xs text-slate-500">
                发送至大模型前自动替换敏感信息，收到审核意见后按映射表自动还原
              </p>
            </div>
          </div>

          <div className="flex items-center gap-2">
            {preview && (
              <span className="rounded-full bg-indigo-50 px-2.5 py-1 text-xs font-medium text-indigo-700">
                共命中 {preview.total_hits} 处
              </span>
            )}
            <button
              type="button"
              onClick={onRefresh}
              disabled={loading}
              className="inline-flex items-center gap-1 rounded-md border border-slate-200 bg-white px-2.5 py-1.5 text-xs font-medium text-slate-700 hover:bg-slate-50 disabled:opacity-50"
            >
              <RefreshCw className={`h-3.5 w-3.5 ${loading ? "animate-spin" : ""}`} />
              刷新
            </button>
            <button
              type="button"
              onClick={onClose}
              aria-label="关闭弹窗"
              className="rounded-md p-1.5 text-slate-500 hover:bg-slate-200/70 hover:text-slate-700"
            >
              <X className="h-4 w-4" />
            </button>
          </div>
        </div>

        {/* Body */}
        <div className="workbench-scroll flex-1 space-y-5 overflow-y-auto p-5">
          {loading && (
            <div className="flex items-center justify-center py-12 text-sm text-slate-500">
              正在生成脱敏预览...
            </div>
          )}

          {!loading && error && (
            <div className="rounded-lg border border-rose-200 bg-rose-50 px-4 py-3 text-sm text-rose-700">
              {error}
            </div>
          )}

          {!loading && !error && preview && (
            <>
              {/* Mapping table */}
              <section>
                <div className="mb-2 flex items-center justify-between">
                  <h3 className="text-xs font-semibold tracking-wide text-slate-600 uppercase">
                    占位符映射清单 ({preview.mappings.length})
                  </h3>
                </div>
                {preview.mappings.length === 0 ? (
                  <div className="rounded-lg border border-slate-200 bg-slate-50 px-4 py-3 text-sm text-slate-600">
                    当前文档未命中任何已启用的脱敏规则。可在“规则包与脱敏”页面添加精确词或正则规则。
                  </div>
                ) : (
                  <div className="overflow-hidden rounded-lg border border-slate-200">
                    <table className="w-full border-collapse text-left text-xs">
                      <thead className="bg-slate-50 text-slate-600">
                        <tr>
                          <th className="border-b border-slate-200 px-3 py-2 font-medium">
                            占位符
                          </th>
                          <th className="border-b border-slate-200 px-3 py-2 font-medium">
                            原敏感内容
                          </th>
                          <th className="border-b border-slate-200 px-3 py-2 font-medium">
                            类别
                          </th>
                        </tr>
                      </thead>
                      <tbody className="divide-y divide-slate-100">
                        {preview.mappings.map((mapping) => (
                          <tr key={mapping.placeholder} className="hover:bg-slate-50/70">
                            <td className="px-3 py-2 font-mono font-semibold text-indigo-700">
                              {mapping.placeholder}
                            </td>
                            <td className="px-3 py-2 text-slate-800">{mapping.original}</td>
                            <td className="px-3 py-2">
                              <span className="rounded bg-slate-100 px-2 py-0.5 text-[11px] font-medium text-slate-600">
                                {mapping.category}
                              </span>
                            </td>
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  </div>
                )}
              </section>

              {/* Block comparison */}
              <section>
                <div className="mb-2 flex items-center justify-between">
                  <h3 className="text-xs font-semibold tracking-wide text-slate-600 uppercase">
                    段落脱敏对照 ({visibleItems.length}/{preview.items.length})
                  </h3>
                  <label className="inline-flex cursor-pointer items-center gap-1.5 text-xs text-slate-600">
                    <input
                      type="checkbox"
                      checked={onlyChanged}
                      onChange={(e) => setOnlyChanged(e.target.checked)}
                      className="rounded border-slate-300 text-indigo-600 focus:ring-indigo-500"
                    />
                    仅显示命中段落
                  </label>
                </div>

                {visibleItems.length === 0 ? (
                  <div className="rounded-lg border border-dashed border-slate-200 px-4 py-6 text-center text-xs text-slate-500">
                    暂无发生替换的段落
                  </div>
                ) : (
                  <div className="space-y-3">
                    {visibleItems.map((item) => (
                      <div
                        key={item.block_id}
                        className="rounded-lg border border-slate-200 bg-slate-50/50 p-3"
                      >
                        <div className="mb-1.5 flex items-center justify-between text-[11px] text-slate-500">
                          <span className="font-mono">块 #{item.block_id}</span>
                          {item.changed ? (
                            <span className="rounded bg-indigo-50 px-1.5 py-0.5 font-medium text-indigo-700">
                              已脱敏
                            </span>
                          ) : (
                            <span className="rounded bg-slate-100 px-1.5 py-0.5 text-slate-500">
                              无变化
                            </span>
                          )}
                        </div>
                        <div className="grid gap-2 md:grid-cols-2">
                          <div className="rounded border border-slate-200/80 bg-white p-2.5 text-xs leading-6 text-slate-600">
                            <div className="mb-1 text-[10px] font-semibold text-slate-400">
                              原文片段
                            </div>
                            <div className="whitespace-pre-wrap break-words">
                              {item.original_text}
                            </div>
                          </div>
                          <div className="rounded border border-indigo-200/80 bg-indigo-50/25 p-2.5 text-xs leading-6 text-slate-800">
                            <div className="mb-1 text-[10px] font-semibold text-indigo-600">
                              发送给大模型的脱敏文本
                            </div>
                            <div className="whitespace-pre-wrap break-words">
                              {renderMaskedLine(item.masked_text)}
                            </div>
                          </div>
                        </div>
                      </div>
                    ))}
                  </div>
                )}
              </section>
            </>
          )}
        </div>

        {/* Footer */}
        <div className="flex items-center justify-between border-t border-slate-200 bg-slate-50 px-5 py-3">
          <span className="text-xs text-slate-500">
            本地可逆脱敏网关仅在“离线+大模型”模式且开启脱敏时生效
          </span>
          <button
            type="button"
            onClick={onClose}
            className="rounded-md bg-slate-800 px-4 py-1.5 text-xs font-medium text-white hover:bg-slate-700"
          >
            关闭
          </button>
        </div>
      </div>
    </div>
  );
}
