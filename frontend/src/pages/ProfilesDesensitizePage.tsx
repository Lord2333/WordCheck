import {
  AlertCircle,
  CheckCircle2,
  FlaskConical,
  Loader2,
  Lock,
  Plus,
  RefreshCw,
  Save,
  ShieldCheck,
  SlidersHorizontal,
  Trash2,
  X,
} from "lucide-react";
import { useCallback, useEffect, useMemo, useState } from "react";
import { ApiError, apiClient } from "../api/client";
import type {
  DesensitizeMatchType,
  DesensitizeRule,
  LexiconTag,
  ReviewProfile,
  TestDesensitizeResponse,
} from "../api/types";

interface HardRuleMeta {
  key: string;
  label: string;
  description: string;
}

const HARD_RULES: HardRuleMeta[] = [
  {
    key: "numbering_and_refs",
    label: "章节编号与图表交叉引用",
    description: "检测多级标题跳号、重复号及“见表X/图X”引用目标缺失",
  },
  {
    key: "term_consistency",
    label: "全文术语一致性",
    description: "检测同一文档中同类专业术语异形写法混用",
  },
  {
    key: "undefined_acronym",
    label: "首次缩写未定义提示",
    description: "检测英文缩略词首次出现时未标注中文全称",
  },
  {
    key: "unit_casing",
    label: "物理量与工程单位大小写",
    description: "校验 MPa、kV、mA、GHz、kWh 等国际单位大小写规范",
  },
  {
    key: "punctuation_and_width",
    label: "中英文标点与全半角混用",
    description: "校验中文语境半角标点、配对括号缺失与异常空格",
  },
];

const DEFAULT_HARD_RULES_STATE: Record<string, boolean> = {
  numbering_and_refs: true,
  term_consistency: true,
  undefined_acronym: false,
  unit_casing: true,
  punctuation_and_width: true,
};

const DEFAULT_SYSTEM_PROMPT =
  "你是一名严谨的技术报告审校专家。请检查给定技术文档片段中的语病、语句规范、上下文概念误用与逻辑矛盾。原文中的脱敏占位符（如 [[ORG_01]]）必须原样保留，不要猜解或删除。";

const DEFAULT_CHECKLIST: string[] = [
  "语病、成分残缺与指代不明检查",
  "专业术语与易混概念的上下文准确性",
  "前后技术指标、数值与结论逻辑一致性",
];

function formatError(err: unknown): string {
  if (err instanceof ApiError) {
    return err.detail;
  }
  if (err instanceof Error) {
    return err.message;
  }
  return "操作失败，请稍后重试";
}

function renderMaskedWithHighlight(text: string) {
  const parts = text.split(/(\[\[[^\[\]\r\n]+\]\])/g);
  return parts.map((part, idx) => {
    if (/^\[\[[^\[\]\r\n]+\]\]$/.test(part)) {
      return (
        <span
          key={idx}
          className="inline-block rounded bg-indigo-100 px-1 py-0.5 font-mono text-[11px] font-semibold text-indigo-800"
        >
          {part}
        </span>
      );
    }
    return <span key={idx}>{part}</span>;
  });
}

export function ProfilesDesensitizePage() {
  const [profiles, setProfiles] = useState<ReviewProfile[]>([]);
  const [tags, setTags] = useState<LexiconTag[]>([]);
  const [desensitizeRules, setDesensitizeRules] = useState<DesensitizeRule[]>([]);

  const [loading, setLoading] = useState(true);
  const [notice, setNotice] = useState<{ kind: "info" | "error"; text: string } | null>(null);

  // Selected profile editor state
  const [selectedProfileId, setSelectedProfileId] = useState<string | null>(null);
  const [isCreatingProfile, setIsCreatingProfile] = useState(false);

  const [profName, setProfName] = useState("");
  const [profDesc, setProfDesc] = useState("");
  const [enabledRules, setEnabledRules] = useState<Record<string, boolean>>({
    ...DEFAULT_HARD_RULES_STATE,
  });
  const [boundTagIds, setBoundTagIds] = useState<string[]>(["global"]);
  const [primaryTagId, setPrimaryTagId] = useState<string | null>("global");
  const [llmPrompt, setLlmPrompt] = useState(DEFAULT_SYSTEM_PROMPT);
  const [llmChecklist, setLlmChecklist] = useState<string[]>([...DEFAULT_CHECKLIST]);
  const [newChecklistItem, setNewChecklistItem] = useState("");
  const [savingProfile, setSavingProfile] = useState(false);
  const [deletingProfile, setDeletingProfile] = useState(false);

  // Desensitize rule form state
  const [editingRuleId, setEditingRuleId] = useState<string | null>(null);
  const [ruleName, setRuleName] = useState("");
  const [ruleMatchType, setRuleMatchType] = useState<DesensitizeMatchType>("exact");
  const [rulePattern, setRulePattern] = useState("");
  const [ruleCategory, setRuleCategory] = useState("CLIENT");
  const [ruleIsActive, setRuleIsActive] = useState(true);
  const [savingRule, setSavingRule] = useState(false);

  // Live desensitize test sandbox state
  const [testText, setTestText] = useState(
    "星辰科技项目负责人联系邮箱 alice@example.com，服务器地址 10.20.30.40，手机号 13800138000。"
  );
  const [testingDesensitize, setTestingDesensitize] = useState(false);
  const [testResult, setTestResult] = useState<TestDesensitizeResponse | null>(null);
  const [lastTestedText, setLastTestedText] = useState("");

  const populateProfileForm = useCallback((profile: ReviewProfile) => {
    setSelectedProfileId(profile.id);
    setIsCreatingProfile(false);
    setProfName(profile.name);
    setProfDesc(profile.description);
    setEnabledRules({
      ...DEFAULT_HARD_RULES_STATE,
      ...profile.enabled_rules,
    });
    const nextTags = [...profile.tag_ids];
    setBoundTagIds(nextTags);
    const nextPrimary =
      profile.primary_tag_id && nextTags.includes(profile.primary_tag_id)
        ? profile.primary_tag_id
        : nextTags[0] ?? null;
    setPrimaryTagId(nextPrimary);
    setLlmPrompt(profile.llm_system_prompt);
    setLlmChecklist([...profile.llm_checklist]);
    setNewChecklistItem("");
  }, []);

  const loadData = useCallback(async () => {
    setLoading(true);
    try {
      const [loadedProfiles, loadedTags, loadedRules] = await Promise.all([
        apiClient.listProfiles(),
        apiClient.listTags(),
        apiClient.listDesensitizeRules(),
      ]);
      setProfiles(loadedProfiles);
      setTags(loadedTags);
      setDesensitizeRules(loadedRules);

      if (loadedProfiles.length > 0) {
        const preserved = selectedProfileId
          ? loadedProfiles.find((p) => p.id === selectedProfileId)
          : undefined;
        const target =
          preserved ??
          loadedProfiles.find((p) => p.id === "default" || p.is_default) ??
          loadedProfiles[0];
        populateProfileForm(target);
      }
    } catch (err) {
      setNotice({ kind: "error", text: `加载规则包与脱敏配置失败：${formatError(err)}` });
    } finally {
      setLoading(false);
    }
  }, [populateProfileForm, selectedProfileId]);

  useEffect(() => {
    let active = true;
    setLoading(true);
    Promise.all([
      apiClient.listProfiles(),
      apiClient.listTags(),
      apiClient.listDesensitizeRules(),
    ])
      .then(([loadedProfiles, loadedTags, loadedRules]) => {
        if (!active) return;
        setProfiles(loadedProfiles);
        setTags(loadedTags);
        setDesensitizeRules(loadedRules);
        if (loadedProfiles.length > 0) {
          const defaultProf =
            loadedProfiles.find((p) => p.id === "default" || p.is_default) ?? loadedProfiles[0];
          populateProfileForm(defaultProf);
        }
      })
      .catch((err) => {
        if (!active) return;
        setNotice({ kind: "error", text: `加载规则包与脱敏配置失败：${formatError(err)}` });
      })
      .finally(() => {
        if (active) setLoading(false);
      });
    return () => {
      active = false;
    };
  }, [populateProfileForm]);

  const selectedProfile = useMemo(
    () => profiles.find((p) => p.id === selectedProfileId) ?? null,
    [profiles, selectedProfileId]
  );

  const isProtectedDefaultProfile = Boolean(
    !isCreatingProfile &&
      selectedProfile &&
      (selectedProfile.is_default || selectedProfile.id === "default")
  );

  const handleStartNewProfile = () => {
    setIsCreatingProfile(true);
    setSelectedProfileId(null);
    setProfName("");
    setProfDesc("");
    setEnabledRules({ ...DEFAULT_HARD_RULES_STATE });
    const initialTag = tags.some((t) => t.id === "global")
      ? ["global"]
      : tags[0]
        ? [tags[0].id]
        : [];
    setBoundTagIds(initialTag);
    setPrimaryTagId(initialTag[0] ?? null);
    setLlmPrompt(DEFAULT_SYSTEM_PROMPT);
    setLlmChecklist([...DEFAULT_CHECKLIST]);
    setNewChecklistItem("");
    setNotice(null);
  };

  const handleToggleRule = (ruleKey: string) => {
    setEnabledRules((prev) => ({
      ...prev,
      [ruleKey]: !prev[ruleKey],
    }));
  };

  const handleToggleTagBinding = (tagId: string) => {
    const exists = boundTagIds.includes(tagId);
    const next = exists
      ? boundTagIds.filter((id) => id !== tagId)
      : [...boundTagIds, tagId];
    setBoundTagIds(next);
    if (next.length === 0) {
      setPrimaryTagId(null);
    } else if (!primaryTagId || !next.includes(primaryTagId)) {
      setPrimaryTagId(next[0]);
    }
  };

  const handleSelectPrimaryTag = (tagId: string) => {
    if (!boundTagIds.includes(tagId)) return;
    setPrimaryTagId(tagId);
  };

  const handleAddChecklistItem = () => {
    const clean = newChecklistItem.trim();
    if (!clean) return;
    setLlmChecklist((prev) => [...prev, clean]);
    setNewChecklistItem("");
  };

  const handleUpdateChecklistItem = (index: number, value: string) => {
    setLlmChecklist((prev) => prev.map((item, i) => (i === index ? value : item)));
  };

  const handleRemoveChecklistItem = (index: number) => {
    setLlmChecklist((prev) => prev.filter((_, i) => i !== index));
  };

  const handleSaveProfile = async (e: React.FormEvent) => {
    e.preventDefault();
    const cleanName = profName.trim();
    if (!cleanName) {
      setNotice({ kind: "error", text: "请输入规则包名称" });
      return;
    }

    const sanitizedChecklist = llmChecklist.map((s) => s.trim()).filter(Boolean);
    const effectivePrimary =
      boundTagIds.length === 0
        ? null
        : primaryTagId && boundTagIds.includes(primaryTagId)
          ? primaryTagId
          : boundTagIds[0];

    setSavingProfile(true);
    setNotice(null);
    try {
      if (isCreatingProfile || !selectedProfileId) {
        const created = await apiClient.createProfile({
          name: cleanName,
          description: profDesc.trim(),
          enabled_rules: enabledRules,
          llm_system_prompt: llmPrompt,
          llm_checklist: sanitizedChecklist,
          tag_ids: boundTagIds,
          primary_tag_id: effectivePrimary,
        });
        setProfiles((prev) => [...prev, created]);
        populateProfileForm(created);
        setNotice({ kind: "info", text: `已新建规则包“${created.name}”。` });
      } else {
        const updated = await apiClient.updateProfile(selectedProfileId, {
          name: cleanName,
          description: profDesc.trim(),
          enabled_rules: enabledRules,
          llm_system_prompt: llmPrompt,
          llm_checklist: sanitizedChecklist,
          tag_ids: boundTagIds,
          primary_tag_id: effectivePrimary,
        });
        setProfiles((prev) => prev.map((p) => (p.id === updated.id ? updated : p)));
        populateProfileForm(updated);
        setNotice({ kind: "info", text: `已保存规则包“${updated.name}”配置。` });
      }
    } catch (err) {
      setNotice({ kind: "error", text: `保存规则包失败：${formatError(err)}` });
    } finally {
      setSavingProfile(false);
    }
  };

  const handleDeleteProfile = async () => {
    if (!selectedProfile || isProtectedDefaultProfile) return;
    setDeletingProfile(true);
    setNotice(null);
    try {
      await apiClient.deleteProfile(selectedProfile.id);
      const remaining = profiles.filter((p) => p.id !== selectedProfile.id);
      setProfiles(remaining);
      if (remaining.length > 0) {
        const fallback =
          remaining.find((p) => p.id === "default" || p.is_default) ?? remaining[0];
        populateProfileForm(fallback);
      } else {
        handleStartNewProfile();
      }
      setNotice({ kind: "info", text: `已删除规则包“${selectedProfile.name}”。` });
    } catch (err) {
      setNotice({ kind: "error", text: `删除规则包失败：${formatError(err)}` });
    } finally {
      setDeletingProfile(false);
    }
  };

  // Desensitize rules CRUD
  const resetRuleForm = () => {
    setEditingRuleId(null);
    setRuleName("");
    setRuleMatchType("exact");
    setRulePattern("");
    setRuleCategory("CLIENT");
    setRuleIsActive(true);
  };

  const handleEditDesensitizeRule = (rule: DesensitizeRule) => {
    setEditingRuleId(rule.id);
    setRuleName(rule.name);
    setRuleMatchType(rule.match_type);
    setRulePattern(rule.pattern);
    setRuleCategory(rule.category);
    setRuleIsActive(rule.is_active);
  };

  const handleSaveDesensitizeRule = async (e: React.FormEvent) => {
    e.preventDefault();
    const cleanName = ruleName.trim();
    if (!cleanName || !rulePattern) {
      setNotice({ kind: "error", text: "请填写脱敏规则名称与匹配内容" });
      return;
    }
    const normalizedCategory = ruleCategory.trim().toUpperCase() || "SENSITIVE";
    setSavingRule(true);
    setNotice(null);
    try {
      if (editingRuleId) {
        const updated = await apiClient.updateDesensitizeRule(editingRuleId, {
          name: cleanName,
          match_type: ruleMatchType,
          pattern: rulePattern,
          category: normalizedCategory,
          is_active: ruleIsActive,
        });
        setDesensitizeRules((prev) => prev.map((r) => (r.id === updated.id ? updated : r)));
        resetRuleForm();
        setNotice({ kind: "info", text: `已更新脱敏规则“${updated.name}”。` });
      } else {
        const created = await apiClient.createDesensitizeRule({
          name: cleanName,
          match_type: ruleMatchType,
          pattern: rulePattern,
          category: normalizedCategory,
          is_active: ruleIsActive,
        });
        setDesensitizeRules((prev) => [...prev, created]);
        resetRuleForm();
        setNotice({ kind: "info", text: `已新增脱敏规则“${created.name}”。` });
      }
    } catch (err) {
      setNotice({ kind: "error", text: `保存脱敏规则失败：${formatError(err)}` });
    } finally {
      setSavingRule(false);
    }
  };

  const handleToggleDesensitizeRule = async (rule: DesensitizeRule) => {
    setNotice(null);
    try {
      const updated = await apiClient.updateDesensitizeRule(rule.id, {
        is_active: !rule.is_active,
      });
      setDesensitizeRules((prev) => prev.map((r) => (r.id === updated.id ? updated : r)));
    } catch (err) {
      setNotice({ kind: "error", text: `切换规则启用状态失败：${formatError(err)}` });
    }
  };

  const handleDeleteDesensitizeRule = async (rule: DesensitizeRule) => {
    setNotice(null);
    try {
      await apiClient.deleteDesensitizeRule(rule.id);
      setDesensitizeRules((prev) => prev.filter((r) => r.id !== rule.id));
      if (editingRuleId === rule.id) {
        resetRuleForm();
      }
      setNotice({ kind: "info", text: `已删除脱敏规则“${rule.name}”。` });
    } catch (err) {
      setNotice({ kind: "error", text: `删除脱敏规则失败：${formatError(err)}` });
    }
  };

  const handleRunDesensitizeTest = async () => {
    setTestingDesensitize(true);
    setNotice(null);
    try {
      const resp = await apiClient.testDesensitizeRules({ text: testText });
      setTestResult(resp);
      setLastTestedText(testText);
    } catch (err) {
      setNotice({ kind: "error", text: `执行脱敏测试失败：${formatError(err)}` });
    } finally {
      setTestingDesensitize(false);
    }
  };

  return (
    <div className="mx-auto max-w-7xl space-y-5 px-4 py-5 sm:px-6">
      {/* Header Row */}
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <h1 className="text-base font-semibold text-slate-900">规则包与可逆脱敏配置</h1>
          <p className="mt-0.5 text-xs text-slate-500">
            按业务条线组合硬规则、多选词库分组及大模型审校清单，并自定义发送前本地可逆脱敏策略。
          </p>
        </div>
        <button
          type="button"
          onClick={() => void loadData()}
          disabled={loading}
          className="inline-flex items-center gap-1.5 rounded-lg border border-slate-200 bg-white px-3 py-1.5 text-xs font-medium text-slate-600 hover:bg-slate-50 disabled:opacity-50"
        >
          <RefreshCw className={`h-3.5 w-3.5 ${loading ? "animate-spin" : ""}`} />
          刷新配置
        </button>
      </div>

      {/* Notice Banner */}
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

      {/* Section 1: Review Profiles Management */}
      <section className="overflow-hidden rounded-xl border border-slate-200 bg-white shadow-xs">
        <div className="flex flex-wrap items-center justify-between gap-2 border-b border-slate-200 bg-slate-50/80 px-5 py-3.5">
          <div className="flex items-center gap-2">
            <SlidersHorizontal className="h-4 w-4 text-blue-600" />
            <h2 className="text-sm font-semibold text-slate-900">审校规则包（Profiles）</h2>
          </div>
          <button
            type="button"
            onClick={handleStartNewProfile}
            className="inline-flex items-center gap-1 rounded-lg bg-slate-900 px-3 py-1.5 text-xs font-medium text-white hover:bg-slate-800"
          >
            <Plus className="h-3.5 w-3.5" />
            新建规则包
          </button>
        </div>

        <div className="grid divide-y divide-slate-200 lg:grid-cols-[260px_1fr] lg:divide-x lg:divide-y-0">
          {/* Profile Selector Sidebar */}
          <aside className="space-y-1.5 bg-slate-50/40 p-3.5">
            {profiles.map((prof) => {
              const active = !isCreatingProfile && selectedProfileId === prof.id;
              return (
                <button
                  key={prof.id}
                  type="button"
                  onClick={() => populateProfileForm(prof)}
                  className={`w-full rounded-lg border px-3 py-2.5 text-left transition-colors ${
                    active
                      ? "border-blue-300 bg-blue-50/70 text-blue-900"
                      : "border-transparent bg-white text-slate-700 hover:border-slate-200 hover:bg-slate-50"
                  }`}
                >
                  <div className="flex items-center justify-between gap-1.5">
                    <span className="truncate text-xs font-semibold">{prof.name}</span>
                    {(prof.is_default || prof.id === "default") && (
                      <span className="shrink-0 rounded bg-slate-200/80 px-1.5 py-0.5 text-[10px] font-medium text-slate-600">
                        默认
                      </span>
                    )}
                  </div>
                  <p className="mt-1 line-clamp-1 text-[11px] text-slate-500">
                    已绑定 {prof.tag_ids.length} 个词库分组
                  </p>
                </button>
              );
            })}
            {isCreatingProfile && (
              <div className="rounded-lg border border-dashed border-blue-400 bg-blue-50/50 px-3 py-2 text-xs font-medium text-blue-700">
                + 正在创建新规则包...
              </div>
            )}
          </aside>

          {/* Profile Editor Form */}
          <form onSubmit={(e) => void handleSaveProfile(e)} className="space-y-5 p-5">
            <div className="grid gap-3 md:grid-cols-2">
              <label className="block text-xs text-slate-700">
                <span className="mb-1 block font-medium">规则包名称</span>
                <input
                  type="text"
                  aria-label="规则包名称"
                  value={profName}
                  onChange={(e) => setProfName(e.target.value)}
                  placeholder="如：电力可研报告专项规则包"
                  className="w-full rounded-lg border border-slate-300 bg-white px-3 py-1.5 text-xs text-slate-900 focus:border-blue-500 focus:outline-none"
                />
              </label>

              <label className="block text-xs text-slate-700">
                <span className="mb-1 block font-medium">规则包说明</span>
                <input
                  type="text"
                  aria-label="规则包说明"
                  value={profDesc}
                  onChange={(e) => setProfDesc(e.target.value)}
                  placeholder="适用文档类型及审校侧重点"
                  className="w-full rounded-lg border border-slate-300 bg-white px-3 py-1.5 text-xs text-slate-900 focus:border-blue-500 focus:outline-none"
                />
              </label>
            </div>

            {/* 5 Independent Hard-Rule Switches */}
            <div>
              <h3 className="mb-2 text-xs font-semibold text-slate-700">
                离线硬规则开关（逐项独立启停）
              </h3>
              <div className="grid gap-2.5 md:grid-cols-2">
                {HARD_RULES.map((rule) => {
                  const checked = Boolean(enabledRules[rule.key]);
                  return (
                    <label
                      key={rule.key}
                      className={`flex cursor-pointer items-start gap-2.5 rounded-lg border p-3 transition-colors ${
                        checked
                          ? "border-blue-200 bg-blue-50/30"
                          : "border-slate-200 bg-slate-50/50"
                      }`}
                    >
                      <input
                        type="checkbox"
                        checked={checked}
                        onChange={() => handleToggleRule(rule.key)}
                        className="mt-0.5 rounded border-slate-300 text-blue-600 focus:ring-blue-500"
                      />
                      <div className="min-w-0">
                        <div className="flex items-center gap-1.5 text-xs font-medium text-slate-900">
                          <span>{rule.label}</span>
                          <span className="font-mono text-[10px] text-slate-400">
                            {rule.key}
                          </span>
                        </div>
                        <p className="mt-0.5 text-[11px] leading-relaxed text-slate-500">
                          {rule.description}
                        </p>
                      </div>
                    </label>
                  );
                })}
              </div>
            </div>

            {/* M:N Lexicon Tag Binding + Primary Feedback Write Target */}
            <div>
              <div className="mb-2 flex flex-wrap items-center justify-between gap-2">
                <h3 className="text-xs font-semibold text-slate-700">
                  关联词库分组（支持多选）与默认反哺主写入分组
                </h3>
                <span className="text-[11px] text-slate-500">
                  审校时勾选“记住此规则”或“加入白名单”将默认写入主分组
                </span>
              </div>

              <div className="divide-y divide-slate-100 rounded-lg border border-slate-200">
                {tags.length === 0 ? (
                  <div className="px-4 py-4 text-xs text-slate-400">暂无可选词库分组</div>
                ) : (
                  tags.map((tag) => {
                    const isBound = boundTagIds.includes(tag.id);
                    const isPrimary = isBound && primaryTagId === tag.id;
                    return (
                      <div
                        key={tag.id}
                        className={`flex flex-wrap items-center justify-between gap-3 px-3.5 py-2.5 text-xs ${
                          isBound ? "bg-white" : "bg-slate-50/40 text-slate-500"
                        }`}
                      >
                        <label className="inline-flex cursor-pointer items-center gap-2">
                          <input
                            type="checkbox"
                            aria-label={`关联词库分组 ${tag.name}`}
                            checked={isBound}
                            onChange={() => handleToggleTagBinding(tag.id)}
                            className="rounded border-slate-300 text-blue-600 focus:ring-blue-500"
                          />
                          <span className="font-medium text-slate-900">{tag.name}</span>
                          <span className="font-mono text-[10px] text-slate-400">{tag.id}</span>
                        </label>

                        <label
                          className={`inline-flex items-center gap-1.5 text-[11px] ${
                            isBound ? "cursor-pointer text-slate-700" : "cursor-not-allowed text-slate-400"
                          }`}
                        >
                          <input
                            type="radio"
                            name="primary-feedback-tag"
                            aria-label={`设 ${tag.name} 为默认反哺主分组`}
                            disabled={!isBound}
                            checked={isPrimary}
                            onChange={() => handleSelectPrimaryTag(tag.id)}
                            className="border-slate-300 text-blue-600 focus:ring-blue-500"
                          />
                          <span>{isPrimary ? "默认反哺主分组" : "设为主分组"}</span>
                        </label>
                      </div>
                    );
                  })
                )}
              </div>
            </div>

            {/* LLM System Prompt + Checklist */}
            <div className="grid gap-4 lg:grid-cols-2">
              <div>
                <label className="mb-1.5 block text-xs font-semibold text-slate-700">
                  大模型审校系统提示词（System Prompt）
                </label>
                <textarea
                  aria-label="大模型审校系统提示词"
                  rows={6}
                  value={llmPrompt}
                  onChange={(e) => setLlmPrompt(e.target.value)}
                  className="w-full rounded-lg border border-slate-300 bg-white p-2.5 text-xs leading-relaxed text-slate-800 focus:border-blue-500 focus:outline-none"
                />
              </div>

              <div className="space-y-2">
                <label className="block text-xs font-semibold text-slate-700">
                  大模型审校检查清单（Checklist）
                </label>
                <div className="space-y-1.5">
                  {llmChecklist.map((item, idx) => (
                    <div key={idx} className="flex items-center gap-1.5">
                      <input
                        type="text"
                        aria-label={`检查清单项 ${idx + 1}`}
                        value={item}
                        onChange={(e) => handleUpdateChecklistItem(idx, e.target.value)}
                        className="flex-1 rounded-lg border border-slate-300 bg-white px-2.5 py-1.5 text-xs text-slate-800 focus:border-blue-500 focus:outline-none"
                      />
                      <button
                        type="button"
                        aria-label={`删除检查项 ${idx + 1}`}
                        onClick={() => handleRemoveChecklistItem(idx)}
                        className="rounded-md p-1.5 text-slate-400 hover:bg-rose-50 hover:text-rose-600"
                      >
                        <Trash2 className="h-3.5 w-3.5" />
                      </button>
                    </div>
                  ))}
                </div>
                <div className="flex items-center gap-1.5 pt-1">
                  <input
                    type="text"
                    aria-label="新增检查清单项"
                    value={newChecklistItem}
                    onChange={(e) => setNewChecklistItem(e.target.value)}
                    onKeyDown={(e) => {
                      if (e.key === "Enter") {
                        e.preventDefault();
                        handleAddChecklistItem();
                      }
                    }}
                    placeholder="输入新的大模型检查关注点..."
                    className="flex-1 rounded-lg border border-slate-300 bg-slate-50 px-2.5 py-1.5 text-xs text-slate-800 focus:border-blue-500 focus:bg-white focus:outline-none"
                  />
                  <button
                    type="button"
                    onClick={handleAddChecklistItem}
                    className="inline-flex items-center gap-1 rounded-lg border border-slate-300 bg-white px-2.5 py-1.5 text-xs font-medium text-slate-700 hover:bg-slate-50"
                  >
                    <Plus className="h-3.5 w-3.5" />
                    添加
                  </button>
                </div>
              </div>
            </div>

            {/* Footer actions */}
            <div className="flex flex-wrap items-center justify-between gap-2 border-t border-slate-200 pt-4">
              {!isCreatingProfile && selectedProfile ? (
                <button
                  type="button"
                  disabled={isProtectedDefaultProfile || deletingProfile}
                  title={isProtectedDefaultProfile ? "内置默认规则包不可删除" : "删除当前规则包"}
                  onClick={() => void handleDeleteProfile()}
                  className="inline-flex items-center gap-1.5 rounded-lg border border-rose-200 bg-rose-50/70 px-3 py-1.5 text-xs font-medium text-rose-700 hover:bg-rose-100 disabled:cursor-not-allowed disabled:border-slate-200 disabled:bg-slate-100 disabled:text-slate-400"
                >
                  {isProtectedDefaultProfile ? (
                    <Lock className="h-3.5 w-3.5" />
                  ) : (
                    <Trash2 className="h-3.5 w-3.5" />
                  )}
                  {isProtectedDefaultProfile ? "默认规则包受保护" : "删除规则包"}
                </button>
              ) : (
                <span className="text-xs text-slate-400">正在新建自定义审校规则包</span>
              )}

              <button
                type="submit"
                disabled={savingProfile}
                className="inline-flex items-center gap-1.5 rounded-lg bg-blue-600 px-4 py-1.5 text-xs font-medium text-white hover:bg-blue-700 disabled:opacity-50"
              >
                {savingProfile ? (
                  <Loader2 className="h-3.5 w-3.5 animate-spin" />
                ) : (
                  <Save className="h-3.5 w-3.5" />
                )}
                {isCreatingProfile ? "创建规则包" : "保存规则包"}
              </button>
            </div>
          </form>
        </div>
      </section>

      {/* Section 2: Desensitization Rules CRUD + Live Test Sandbox */}
      <section className="grid gap-5 xl:grid-cols-[1.25fr_1fr]">
        {/* Left: Rules CRUD */}
        <div className="overflow-hidden rounded-xl border border-slate-200 bg-white shadow-xs">
          <div className="flex items-center justify-between border-b border-slate-200 bg-slate-50/80 px-5 py-3.5">
            <div className="flex items-center gap-2">
              <ShieldCheck className="h-4 w-4 text-indigo-600" />
              <h2 className="text-sm font-semibold text-slate-900">
                可逆脱敏规则表 ({desensitizeRules.length})
              </h2>
            </div>
            <span className="text-[11px] text-slate-500">发送大模型前自动替换，返回后精准还原</span>
          </div>

          <div className="space-y-4 p-5">
            <form
              onSubmit={(e) => void handleSaveDesensitizeRule(e)}
              className="space-y-2.5 rounded-lg border border-slate-200 bg-slate-50/70 p-3.5"
            >
              <div className="grid gap-2.5 sm:grid-cols-3">
                <input
                  type="text"
                  aria-label="脱敏规则名称"
                  value={ruleName}
                  onChange={(e) => setRuleName(e.target.value)}
                  placeholder="规则名称（如：客户单位名）"
                  className="rounded-lg border border-slate-300 bg-white px-2.5 py-1.5 text-xs text-slate-800 focus:border-blue-500 focus:outline-none"
                />
                <select
                  aria-label="脱敏匹配模式"
                  value={ruleMatchType}
                  onChange={(e) => setRuleMatchType(e.target.value as DesensitizeMatchType)}
                  className="rounded-lg border border-slate-300 bg-white px-2.5 py-1.5 text-xs text-slate-700 focus:border-blue-500 focus:outline-none"
                >
                  <option value="exact">精确匹配 (exact)</option>
                  <option value="regex">正则匹配 (regex)</option>
                </select>
                <input
                  type="text"
                  aria-label="脱敏占位符类别"
                  value={ruleCategory}
                  onChange={(e) => setRuleCategory(e.target.value)}
                  placeholder="占位符类别（如 CLIENT / PROJECT）"
                  className="rounded-lg border border-slate-300 bg-white px-2.5 py-1.5 font-mono text-xs uppercase text-slate-800 focus:border-blue-500 focus:outline-none"
                />
              </div>

              <div className="flex flex-wrap items-center gap-2">
                <input
                  type="text"
                  aria-label="脱敏匹配模式内容"
                  value={rulePattern}
                  onChange={(e) => setRulePattern(e.target.value)}
                  placeholder={
                    ruleMatchType === "regex"
                      ? "输入 Python 正则表达式（如 PRJ-\\d{4}）"
                      : "输入精确敏感词（如 星辰科技）"
                  }
                  className="min-w-[200px] flex-1 rounded-lg border border-slate-300 bg-white px-2.5 py-1.5 font-mono text-xs text-slate-800 focus:border-blue-500 focus:outline-none"
                />
                <label className="inline-flex cursor-pointer items-center gap-1.5 text-xs text-slate-600">
                  <input
                    type="checkbox"
                    checked={ruleIsActive}
                    onChange={(e) => setRuleIsActive(e.target.checked)}
                    className="rounded border-slate-300 text-indigo-600"
                  />
                  启用
                </label>
                <button
                  type="submit"
                  disabled={savingRule}
                  className="inline-flex items-center gap-1 rounded-lg bg-indigo-600 px-3 py-1.5 text-xs font-medium text-white hover:bg-indigo-700 disabled:opacity-50"
                >
                  <Plus className="h-3.5 w-3.5" />
                  {editingRuleId ? "保存规则" : "新增脱敏规则"}
                </button>
                {editingRuleId && (
                  <button
                    type="button"
                    onClick={resetRuleForm}
                    className="rounded-lg border border-slate-300 bg-white px-2.5 py-1.5 text-xs text-slate-600 hover:bg-slate-50"
                  >
                    取消
                  </button>
                )}
              </div>
            </form>

            <div className="overflow-x-auto rounded-lg border border-slate-200">
              <table className="w-full border-collapse text-left text-xs">
                <thead className="bg-slate-50 text-slate-600">
                  <tr>
                    <th className="border-b border-slate-200 px-3 py-2 font-medium">规则名称</th>
                    <th className="border-b border-slate-200 px-3 py-2 font-medium">模式</th>
                    <th className="border-b border-slate-200 px-3 py-2 font-medium">匹配表达式</th>
                    <th className="border-b border-slate-200 px-3 py-2 font-medium">类别</th>
                    <th className="border-b border-slate-200 px-3 py-2 font-medium">状态</th>
                    <th className="border-b border-slate-200 px-3 py-2 text-right font-medium">操作</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-slate-100">
                  {desensitizeRules.length === 0 ? (
                    <tr>
                      <td colSpan={6} className="px-4 py-6 text-center text-slate-400">
                        暂无脱敏规则。
                      </td>
                    </tr>
                  ) : (
                    desensitizeRules.map((rule) => (
                      <tr key={rule.id} className="hover:bg-slate-50/70">
                        <td className="px-3 py-2 font-medium text-slate-900">{rule.name}</td>
                        <td className="px-3 py-2">
                          <span
                            className={`rounded px-1.5 py-0.5 font-mono text-[10px] font-medium ${
                              rule.match_type === "regex"
                                ? "bg-violet-50 text-violet-700"
                                : "bg-blue-50 text-blue-700"
                            }`}
                          >
                            {rule.match_type}
                          </span>
                        </td>
                        <td
                          className="max-w-[180px] truncate px-3 py-2 font-mono text-[11px] text-slate-600"
                          title={rule.pattern}
                        >
                          {rule.pattern}
                        </td>
                        <td className="px-3 py-2">
                          <span className="rounded bg-indigo-50 px-1.5 py-0.5 font-mono text-[10px] font-semibold text-indigo-700">
                            {rule.category}
                          </span>
                        </td>
                        <td className="px-3 py-2">
                          <button
                            type="button"
                            onClick={() => void handleToggleDesensitizeRule(rule)}
                            className={`rounded-full px-2 py-0.5 text-[11px] font-medium ${
                              rule.is_active
                                ? "bg-emerald-50 text-emerald-700 hover:bg-emerald-100"
                                : "bg-slate-100 text-slate-500 hover:bg-slate-200"
                            }`}
                          >
                            {rule.is_active ? "已启用" : "已停用"}
                          </button>
                        </td>
                        <td className="px-3 py-2 text-right">
                          <div className="inline-flex items-center gap-1">
                            <button
                              type="button"
                              onClick={() => handleEditDesensitizeRule(rule)}
                              className="rounded px-2 py-1 text-slate-600 hover:bg-slate-100"
                            >
                              编辑
                            </button>
                            <button
                              type="button"
                              onClick={() => void handleDeleteDesensitizeRule(rule)}
                              className="inline-flex items-center gap-1 rounded px-2 py-1 text-rose-600 hover:bg-rose-50"
                            >
                              <Trash2 className="h-3 w-3" />
                              删除
                            </button>
                          </div>
                        </td>
                      </tr>
                    ))
                  )}
                </tbody>
              </table>
            </div>
          </div>
        </div>

        {/* Right: Live Desensitize / Restore Sandbox */}
        <div className="overflow-hidden rounded-xl border border-slate-200 bg-white shadow-xs">
          <div className="flex items-center justify-between border-b border-slate-200 bg-slate-50/80 px-5 py-3.5">
            <div className="flex items-center gap-2">
              <FlaskConical className="h-4 w-4 text-indigo-600" />
              <h2 className="text-sm font-semibold text-slate-900">实时脱敏 / 还原测试盒</h2>
            </div>
            {testResult && (
              <span className="rounded-full bg-indigo-50 px-2.5 py-0.5 text-[11px] font-medium text-indigo-700">
                命中 {testResult.total_hits} 处
              </span>
            )}
          </div>

          <div className="space-y-4 p-5">
            <div>
              <label className="mb-1 block text-xs font-medium text-slate-700">
                测试输入文本
              </label>
              <textarea
                aria-label="测试输入文本"
                rows={4}
                value={testText}
                onChange={(e) => setTestText(e.target.value)}
                placeholder="输入包含客户名称、项目代号、IP、邮箱或手机号的测试段落..."
                className="w-full rounded-lg border border-slate-300 bg-white p-2.5 text-xs leading-relaxed text-slate-800 focus:border-indigo-500 focus:outline-none"
              />
              <div className="mt-2 flex justify-end">
                <button
                  type="button"
                  disabled={testingDesensitize}
                  onClick={() => void handleRunDesensitizeTest()}
                  className="inline-flex items-center gap-1.5 rounded-lg bg-indigo-600 px-3.5 py-1.5 text-xs font-medium text-white hover:bg-indigo-700 disabled:opacity-50"
                >
                  {testingDesensitize ? (
                    <Loader2 className="h-3.5 w-3.5 animate-spin" />
                  ) : (
                    <FlaskConical className="h-3.5 w-3.5" />
                  )}
                  执行脱敏/还原测试
                </button>
              </div>
            </div>

            {testResult && (
              <div className="space-y-3 border-t border-slate-100 pt-3">
                <div>
                  <div className="mb-1 text-[11px] font-semibold text-indigo-700">
                    脱敏后文本（发送给大模型）
                  </div>
                  <div
                    data-testid="desensitize-masked-output"
                    className="rounded-lg border border-indigo-200 bg-indigo-50/30 p-3 text-xs leading-6 text-slate-800 whitespace-pre-wrap break-words"
                  >
                    {renderMaskedWithHighlight(testResult.masked_text)}
                  </div>
                </div>

                <div>
                  <div className="mb-1 flex items-center justify-between">
                    <span className="text-[11px] font-semibold text-emerald-700">
                      映射还原后文本（本地回填结果）
                    </span>
                    {testResult.restored_text === lastTestedText && (
                      <span className="rounded bg-emerald-50 px-1.5 py-0.5 text-[10px] font-medium text-emerald-700">
                        往返无损一致
                      </span>
                    )}
                  </div>
                  <div
                    data-testid="desensitize-restored-output"
                    className="rounded-lg border border-emerald-200 bg-emerald-50/25 p-3 text-xs leading-6 text-slate-800 whitespace-pre-wrap break-words"
                  >
                    {testResult.restored_text}
                  </div>
                </div>

                <div>
                  <div className="mb-1 text-[11px] font-semibold text-slate-600">
                    占位符映射明细 ({testResult.mappings.length})
                  </div>
                  {testResult.mappings.length === 0 ? (
                    <div className="rounded-lg border border-slate-200 bg-slate-50 px-3 py-2 text-xs text-slate-500">
                      未命中任何已启用的脱敏规则。
                    </div>
                  ) : (
                    <div className="overflow-hidden rounded-lg border border-slate-200">
                      <table className="w-full border-collapse text-left text-xs">
                        <thead className="bg-slate-50 text-slate-600">
                          <tr>
                            <th className="border-b border-slate-200 px-2.5 py-1.5 font-medium">
                              占位符
                            </th>
                            <th className="border-b border-slate-200 px-2.5 py-1.5 font-medium">
                              原敏感词
                            </th>
                            <th className="border-b border-slate-200 px-2.5 py-1.5 font-medium">
                              类别
                            </th>
                          </tr>
                        </thead>
                        <tbody className="divide-y divide-slate-100">
                          {testResult.mappings.map((m) => (
                            <tr key={m.placeholder}>
                              <td className="px-2.5 py-1.5 font-mono font-semibold text-indigo-700">
                                {m.placeholder}
                              </td>
                              <td className="px-2.5 py-1.5 text-slate-800">{m.original}</td>
                              <td className="px-2.5 py-1.5 font-mono text-[11px] text-slate-500">
                                {m.category}
                              </td>
                            </tr>
                          ))}
                        </tbody>
                      </table>
                    </div>
                  )}
                </div>
              </div>
            )}
          </div>
        </div>
      </section>
    </div>
  );
}
