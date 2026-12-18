import {
  BookmarkPlus,
  Check,
  CheckCheck,
  EyeOff,
  Filter,
  Loader2,
  Sparkles,
} from "lucide-react";
import { useEffect, useMemo, useState } from "react";
import type {
  DocumentBlock,
  IssueSource,
  IssueStatus,
  LexiconTag,
  ReviewIssue,
} from "../api/types";
import { classifyIssueTone } from "../utils/highlight";

export interface IssueListPaneProps {
  issues: ReviewIssue[];
  blocksById: Record<string, DocumentBlock>;
  tags: LexiconTag[];
  defaultTargetTagId: string;
  selectedIssueId: string | null;
  isReviewing: boolean;
  busyIssueId: string | null;
  isBatchAccepting: boolean;
  onSelectIssue: (issue: ReviewIssue) => void;
  onAcceptIssue: (
    issue: ReviewIssue,
    options: { rememberRule: boolean; targetTagId: string | null }
  ) => void;
  onIgnoreIssue: (issue: ReviewIssue) => void;
  onWhitelistIssue: (issue: ReviewIssue, targetTagId: string | null) => void;
  onBatchAccept: () => void;
}

type StatusFilter = IssueStatus | "all";
type SourceFilter = IssueSource | "all";

const STATUS_TABS: Array<{ key: StatusFilter; label: string }> = [
  { key: "pending", label: "待处理" },
  { key: "accepted", label: "已采纳" },
  { key: "ignored", label: "已忽略" },
  { key: "superseded", label: "已失效" },
  { key: "all", label: "全部" },
];

const SOURCE_LABELS: Record<IssueSource, string> = {
  lexicon: "本地词库",
  hard_rule: "硬规范",
  llm: "大模型",
  hybrid: "综合校验",
};

const STATUS_LABELS: Record<IssueStatus, string> = {
  pending: "待处理",
  accepted: "已采纳",
  ignored: "已忽略",
  superseded: "已失效",
};

const CATEGORY_LABELS: Record<string, string> = {
  typo: "错别字/术语",
  deprecated_term: "禁用/过时词",
  confused_concept: "易混概念",
  numbering: "编号规范",
  cross_ref: "交叉引用",
  numbering_and_refs: "编号与引用",
  term_consistency: "术语一致",
  undefined_acronym: "缩写定义",
  unit: "工程单位",
  unit_casing: "工程单位",
  punctuation: "标点格式",
  punctuation_and_width: "标点与全半角",
  grammar: "语病表达",
  logic: "逻辑一致性",
  summary_consistency: "摘要一致性",
  general: "通用建议",
};

const SEVERITY_STYLES: Record<ReviewIssue["severity"], string> = {
  error: "bg-rose-50 text-rose-700 border-rose-200",
  warning: "bg-amber-50 text-amber-800 border-amber-200",
  info: "bg-sky-50 text-sky-700 border-sky-200",
};

const SEVERITY_LABELS: Record<ReviewIssue["severity"], string> = {
  error: "错误",
  warning: "警告",
  info: "提示",
};

const BATCH_ELIGIBLE_SOURCES = new Set<IssueSource>(["lexicon", "hard_rule", "hybrid"]);
const BATCH_EXCLUDED_CATEGORIES = new Set<string>(["confused_concept"]);
const BATCH_EXCLUDED_RULE_CODES = new Set<string>([
  "lexicon_indoc_homophone",
  "lexicon_indoc_fuzzy_pinyin",
  "lexicon_fuzzy_pinyin",
  "lexicon_edit_distance",
  "offline_csc_homophone",
]);
const BATCH_REAL_WORD_MIN_CONFIDENCE = 0.9;
const BATCH_CONFIRM_THRESHOLD = 10;

export function isIssueBatchAcceptable(
  issue: ReviewIssue,
  block: DocumentBlock | undefined,
  minConfidence = 0.85
): boolean {
  if (issue.status !== "pending") return false;
  if (issue.is_paragraph_level) return false;
  if (!issue.suggested_text || issue.original_text === issue.suggested_text) return false;
  if (!block?.editable) return false;
  if (!BATCH_ELIGIBLE_SOURCES.has(issue.source)) return false;
  if (BATCH_EXCLUDED_CATEGORIES.has(issue.category)) return false;

  const ruleCode = (issue.rule_code ?? "").trim();
  if (BATCH_EXCLUDED_RULE_CODES.has(ruleCode)) return false;
  const rawCodes = ruleCode
    .split(",")
    .map((c) => c.trim())
    .filter(Boolean);
  if (
    rawCodes.length > 0 &&
    issue.source !== "hybrid" &&
    rawCodes.every((c) => BATCH_EXCLUDED_RULE_CODES.has(c))
  ) {
    return false;
  }

  if (issue.confidence < minConfidence) return false;
  if (
    ruleCode === "lexicon_real_word_homophone" &&
    issue.confidence < Math.max(minConfidence, BATCH_REAL_WORD_MIN_CONFIDENCE)
  ) {
    return false;
  }

  for (const ps of block.protected_spans ?? []) {
    if (ps.start < ps.end && issue.start_offset < ps.end && issue.end_offset > ps.start) {
      return false;
    }
  }

  return true;
}

function formatCategoryLabel(category: string): string {
  return CATEGORY_LABELS[category] ?? category;
}

export function IssueListPane({
  issues,
  blocksById,
  tags,
  defaultTargetTagId,
  selectedIssueId,
  isReviewing,
  busyIssueId,
  isBatchAccepting,
  onSelectIssue,
  onAcceptIssue,
  onIgnoreIssue,
  onWhitelistIssue,
  onBatchAccept,
}: IssueListPaneProps) {
  const [statusFilter, setStatusFilter] = useState<StatusFilter>("pending");
  const [sourceFilter, setSourceFilter] = useState<SourceFilter>("all");
  const [categoryFilter, setCategoryFilter] = useState<string>("all");
  const [rememberRuleMap, setRememberRuleMap] = useState<Record<string, boolean>>({});
  const [selectedFeedbackTagId, setSelectedFeedbackTagId] = useState<string>("");
  const [confirmBatchOpen, setConfirmBatchOpen] = useState(false);

  useEffect(() => {
    setConfirmBatchOpen(false);
  }, [issues]);

  const effectiveTargetTagId = selectedFeedbackTagId || defaultTargetTagId || "global";

  const counts = useMemo(() => {
    const summary = { pending: 0, accepted: 0, ignored: 0, superseded: 0, total: issues.length };
    for (const iss of issues) {
      summary[iss.status] += 1;
    }
    return summary;
  }, [issues]);

  const categories = useMemo(() => {
    const set = new Set<string>();
    for (const iss of issues) {
      if (iss.category) {
        set.add(iss.category);
      }
    }
    return Array.from(set).sort();
  }, [issues]);

  const batchAcceptSummary = useMemo(() => {
    const breakdownMap = new Map<string, number>();
    let count = 0;
    for (const iss of issues) {
      if (!isIssueBatchAcceptable(iss, blocksById[iss.block_id])) {
        continue;
      }
      count += 1;
      const label = formatCategoryLabel(iss.category || "general");
      breakdownMap.set(label, (breakdownMap.get(label) ?? 0) + 1);
    }
    const breakdown = Array.from(breakdownMap.entries())
      .map(([label, itemCount]) => ({ label, count: itemCount }))
      .sort((a, b) => b.count - a.count || a.label.localeCompare(b.label, "zh-CN"));

    const breakdownText = breakdown.map((item) => `${item.label} ${item.count} 处`).join("、");
    const tooltip =
      count === 0
        ? "当前无可自动批量采纳的高置信度确定性规则项（已自动排除易混概念与启发式猜测）"
        : `将批量采纳 ${count} 条高置信规则项（含${breakdownText}）；已自动排除易混概念、单证据/启发式猜测及纯大模型建议`;

    return { count, breakdown, breakdownText, tooltip };
  }, [issues, blocksById]);

  const highConfidenceRuleCount = batchAcceptSummary.count;
  const showConfirmPanel =
    confirmBatchOpen &&
    highConfidenceRuleCount >= BATCH_CONFIRM_THRESHOLD &&
    !isBatchAccepting &&
    !isReviewing;

  const handleBatchButtonClick = () => {
    if (highConfidenceRuleCount >= BATCH_CONFIRM_THRESHOLD) {
      setConfirmBatchOpen((open) => !open);
      return;
    }
    setConfirmBatchOpen(false);
    onBatchAccept();
  };

  const handleConfirmBatchAccept = () => {
    setConfirmBatchOpen(false);
    onBatchAccept();
  };

  const filteredIssues = useMemo(() => {
    return issues.filter((iss) => {
      if (statusFilter !== "all" && iss.status !== statusFilter) {
        return false;
      }
      if (sourceFilter !== "all" && iss.source !== sourceFilter) {
        return false;
      }
      if (categoryFilter !== "all" && iss.category !== categoryFilter) {
        return false;
      }
      return true;
    });
  }, [issues, statusFilter, sourceFilter, categoryFilter]);

  return (
    <aside
      aria-label="审校问题清单"
      className="flex h-full flex-col border-l border-slate-200 bg-white"
    >
      {/* Summary header */}
      <div className="border-b border-slate-200 bg-slate-50/70 px-4 py-3">
        <div className="flex items-center justify-between gap-2">
          <h2 className="text-sm font-semibold text-slate-900">审校意见清单</h2>
          <div className="flex items-center gap-2 text-xs">
            <span className="rounded-full bg-rose-50 px-2 py-0.5 font-semibold text-rose-700">
              待处理 {counts.pending}
            </span>
            <span className="rounded-full bg-emerald-50 px-2 py-0.5 font-medium text-emerald-700">
              已采纳 {counts.accepted}
            </span>
            <span className="text-slate-400">共 {counts.total}</span>
          </div>
        </div>

        {/* Status tabs */}
        <div className="mt-2.5 flex flex-wrap gap-1" role="tablist" aria-label="问题状态筛选">
          {STATUS_TABS.map((tab) => {
            const count = tab.key === "all" ? counts.total : counts[tab.key];
            const active = statusFilter === tab.key;
            return (
              <button
                key={tab.key}
                type="button"
                role="tab"
                aria-selected={active}
                onClick={() => setStatusFilter(tab.key)}
                className={`rounded-md px-2 py-1 text-xs font-medium transition ${
                  active
                    ? "bg-slate-900 text-white"
                    : "bg-white text-slate-600 ring-1 ring-slate-200 hover:bg-slate-100"
                }`}
              >
                {tab.label}
                <span className={`ml-1 ${active ? "text-slate-300" : "text-slate-400"}`}>
                  {count}
                </span>
              </button>
            );
          })}
        </div>

        {/* Source & category filters */}
        <div className="mt-2.5 flex flex-wrap items-center gap-2">
          <Filter className="h-3.5 w-3.5 shrink-0 text-slate-400" />
          <select
            aria-label="按来源筛选"
            value={sourceFilter}
            onChange={(e) => setSourceFilter(e.target.value as SourceFilter)}
            className="rounded-md border border-slate-200 bg-white px-2 py-1 text-xs text-slate-700 focus:border-blue-500 focus:outline-none"
          >
            <option value="all">全部来源</option>
            <option value="lexicon">本地词库</option>
            <option value="hard_rule">硬规范</option>
            <option value="llm">大模型</option>
            <option value="hybrid">综合校验</option>
          </select>

          <select
            aria-label="按类别筛选"
            value={categoryFilter}
            onChange={(e) => setCategoryFilter(e.target.value)}
            className="rounded-md border border-slate-200 bg-white px-2 py-1 text-xs text-slate-700 focus:border-blue-500 focus:outline-none"
          >
            <option value="all">全部类别</option>
            {categories.map((cat) => (
              <option key={cat} value={cat}>
                {formatCategoryLabel(cat)}
              </option>
            ))}
          </select>
        </div>

        {/* Batch accept & feedback tag target */}
        <div className="mt-2.5 flex flex-wrap items-center justify-between gap-2 border-t border-slate-200/70 pt-2.5">
          <button
            type="button"
            onClick={handleBatchButtonClick}
            disabled={highConfidenceRuleCount === 0 || isBatchAccepting || isReviewing}
            title={batchAcceptSummary.tooltip}
            className="inline-flex items-center gap-1.5 rounded-lg bg-emerald-600 px-2.5 py-1.5 text-xs font-medium text-white shadow-xs hover:bg-emerald-700 disabled:cursor-not-allowed disabled:opacity-45"
          >
            {isBatchAccepting ? (
              <Loader2 className="h-3.5 w-3.5 animate-spin" />
            ) : (
              <CheckCheck className="h-3.5 w-3.5" />
            )}
            一键采纳高置信规则项
            {highConfidenceRuleCount > 0 ? ` (${highConfidenceRuleCount})` : ""}
          </button>

          {tags.length > 0 && (
            <label className="inline-flex items-center gap-1 text-[11px] text-slate-500">
              <span>反哺词库:</span>
              <select
                aria-label="反哺目标词库分组"
                value={effectiveTargetTagId}
                onChange={(e) => setSelectedFeedbackTagId(e.target.value)}
                className="max-w-[110px] rounded border border-slate-200 bg-white px-1.5 py-0.5 text-[11px] text-slate-700 focus:border-blue-500 focus:outline-none"
              >
                {tags.map((tag) => (
                  <option key={tag.id} value={tag.id}>
                    {tag.name}
                  </option>
                ))}
              </select>
            </label>
          )}
        </div>

        {showConfirmPanel && (
          <div
            data-testid="batch-accept-confirm-panel"
            role="region"
            aria-label="批量采纳确认摘要"
            className="mt-2.5 rounded-lg border border-emerald-200 bg-emerald-50/80 p-2.5 text-xs text-slate-700"
          >
            <p className="font-medium text-emerald-900">
              确认批量采纳 {highConfidenceRuleCount} 条高置信规则修改？
            </p>
            <p className="mt-1 text-[11px] leading-4 text-slate-600">
              包含：{batchAcceptSummary.breakdownText}。已自动排除易混概念、单证据/启发式猜测及纯大模型建议，采纳后可随时撤销。
            </p>
            <div className="mt-2 flex items-center justify-end gap-1.5">
              <button
                type="button"
                onClick={() => setConfirmBatchOpen(false)}
                className="rounded-md border border-slate-200 bg-white px-2 py-1 text-[11px] font-medium text-slate-600 hover:bg-slate-50"
              >
                取消
              </button>
              <button
                type="button"
                onClick={handleConfirmBatchAccept}
                className="rounded-md bg-emerald-600 px-2.5 py-1 text-[11px] font-medium text-white hover:bg-emerald-700"
              >
                确认采纳 ({highConfidenceRuleCount})
              </button>
            </div>
          </div>
        )}
      </div>

      {/* Issue cards list */}
      <div className="workbench-scroll flex-1 space-y-2.5 overflow-y-auto p-3.5">
        {filteredIssues.length === 0 ? (
          <div className="flex flex-col items-center justify-center rounded-xl border border-dashed border-slate-200 px-4 py-12 text-center">
            <Sparkles className="mb-2 h-6 w-6 text-slate-300" />
            <p className="text-sm font-medium text-slate-600">
              {issues.length === 0 ? "尚未检出问题" : "当前筛选条件下无匹配条目"}
            </p>
            <p className="mt-1 text-xs text-slate-400">
              {issues.length === 0
                ? "点击顶部“开始检验”即可运行离线词库、硬规范或混合审核"
                : "可切换上方状态或来源筛选条件查看其他条目"}
            </p>
          </div>
        ) : (
          filteredIssues.map((issue) => {
            const tone = classifyIssueTone(issue);
            const isSelected = selectedIssueId === issue.issue_id;
            const isBusy = busyIssueId === issue.issue_id;
            const targetBlock = blocksById[issue.block_id];
            const canAccept =
              issue.status === "pending" &&
              !issue.is_paragraph_level &&
              Boolean(issue.suggested_text) &&
              Boolean(targetBlock?.editable);
            const rememberRule = Boolean(rememberRuleMap[issue.issue_id]);

            const dotClass =
              tone === "lexicon"
                ? "bg-red-600"
                : tone === "hard_rule"
                  ? "bg-amber-500"
                  : "bg-violet-600";

            return (
              <div
                key={issue.issue_id}
                data-testid={`issue-card-${issue.issue_id}`}
                onClick={() => onSelectIssue(issue)}
                className={`cursor-pointer rounded-xl border p-3 transition ${
                  isSelected
                    ? "border-blue-400 bg-blue-50/35 ring-2 ring-blue-100"
                    : "border-slate-200 bg-white hover:border-slate-300 hover:bg-slate-50/50"
                }`}
              >
                {/* Top badges */}
                <div className="flex flex-wrap items-center justify-between gap-1.5">
                  <div className="flex flex-wrap items-center gap-1.5">
                    <span className={`h-2 w-2 rounded-full ${dotClass}`} />
                    <span className="rounded bg-slate-100 px-1.5 py-0.5 text-[11px] font-medium text-slate-700">
                      {SOURCE_LABELS[issue.source]}
                    </span>
                    <span className="rounded bg-slate-50 px-1.5 py-0.5 text-[11px] text-slate-600 ring-1 ring-slate-200/80">
                      {formatCategoryLabel(issue.category)}
                    </span>
                    <span
                      className={`rounded border px-1.5 py-0.5 text-[10px] font-medium ${SEVERITY_STYLES[issue.severity]}`}
                    >
                      {SEVERITY_LABELS[issue.severity]}
                    </span>
                  </div>
                  <div className="flex items-center gap-1.5 text-[11px] text-slate-400">
                    {issue.status !== "pending" && (
                      <span className="rounded bg-slate-100 px-1.5 py-0.5 font-medium text-slate-600">
                        {STATUS_LABELS[issue.status]}
                      </span>
                    )}
                    <span className="font-mono">{Math.round(issue.confidence * 100)}%</span>
                  </div>
                </div>

                {/* Original -> Suggested diff */}
                <div className="mt-2 rounded-lg bg-slate-50 px-2.5 py-2 text-xs">
                  {issue.is_paragraph_level ? (
                    <div className="flex items-center gap-1.5 text-violet-700">
                      <span className="rounded bg-violet-100 px-1.5 py-0.5 text-[10px] font-semibold">
                        段落级意见
                      </span>
                      <span className="truncate text-slate-600">
                        {issue.original_text || "整段审校建议（请人工核对）"}
                      </span>
                    </div>
                  ) : (
                    <div className="flex flex-wrap items-center gap-1.5 leading-5">
                      <span className="rounded bg-rose-100/80 px-1.5 py-0.5 font-medium text-rose-800 line-through">
                        {issue.original_text}
                      </span>
                      <span className="text-slate-400">→</span>
                      {issue.suggested_text ? (
                        <span className="rounded bg-emerald-100/80 px-1.5 py-0.5 font-semibold text-emerald-800">
                          {issue.suggested_text}
                        </span>
                      ) : (
                        <span className="italic text-slate-400">（建议人工核对）</span>
                      )}
                    </div>
                  )}
                </div>

                {/* Reason */}
                {issue.reason && (
                  <p className="mt-2 text-xs leading-5 text-slate-600">{issue.reason}</p>
                )}

                {/* Pending actions */}
                {issue.status === "pending" && (
                  <div
                    className="mt-2.5 border-t border-slate-100 pt-2"
                    onClick={(e) => e.stopPropagation()}
                  >
                    {!issue.is_paragraph_level && issue.suggested_text && (
                      <label className="mb-2 inline-flex cursor-pointer items-center gap-1.5 text-[11px] text-slate-500">
                        <input
                          type="checkbox"
                          checked={rememberRule}
                          disabled={isBusy || isReviewing}
                          onChange={(e) =>
                            setRememberRuleMap((prev) => ({
                              ...prev,
                              [issue.issue_id]: e.target.checked,
                            }))
                          }
                          className="rounded border-slate-300 text-blue-600 focus:ring-blue-500 disabled:opacity-50"
                        />
                        采纳时记住为易错词规则
                      </label>
                    )}

                    <div className="flex flex-wrap items-center gap-1.5">
                      {!issue.is_paragraph_level && issue.suggested_text && (
                        <button
                          type="button"
                          disabled={!canAccept || isBusy || isReviewing}
                          title={
                            isReviewing
                              ? "审校进行中，暂不可修改"
                              : !targetBlock?.editable
                                ? "该段落为只读状态，暂不支持自动替换"
                                : "应用建议修改到左侧正文"
                          }
                          onClick={() =>
                            onAcceptIssue(issue, {
                              rememberRule,
                              targetTagId: effectiveTargetTagId,
                            })
                          }
                          className="inline-flex items-center gap-1 rounded-md bg-emerald-600 px-2.5 py-1 text-xs font-medium text-white hover:bg-emerald-700 disabled:cursor-not-allowed disabled:opacity-45"
                        >
                          <Check className="h-3.5 w-3.5" />
                          替换/采纳
                        </button>
                      )}

                      <button
                        type="button"
                        disabled={isBusy || isReviewing}
                        onClick={() => onIgnoreIssue(issue)}
                        className="inline-flex items-center gap-1 rounded-md border border-slate-200 bg-white px-2.5 py-1 text-xs font-medium text-slate-700 hover:bg-slate-50 disabled:cursor-not-allowed disabled:opacity-50"
                      >
                        <EyeOff className="h-3.5 w-3.5" />
                        忽略
                      </button>

                      {issue.original_text.trim() && (
                        <button
                          type="button"
                          disabled={isBusy || isReviewing}
                          onClick={() => onWhitelistIssue(issue, effectiveTargetTagId)}
                          className="inline-flex items-center gap-1 rounded-md border border-indigo-200 bg-indigo-50/70 px-2.5 py-1 text-xs font-medium text-indigo-700 hover:bg-indigo-100 disabled:cursor-not-allowed disabled:opacity-50"
                        >
                          <BookmarkPlus className="h-3.5 w-3.5" />
                          加入白名单
                        </button>
                      )}
                    </div>
                  </div>
                )}
              </div>
            );
          })
        )}
      </div>
    </aside>
  );
}
