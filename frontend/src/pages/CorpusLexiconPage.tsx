import {
  AlertCircle,
  BookOpen,
  CheckCircle2,
  Download,
  FileArchive,
  FileUp,
  FolderKanban,
  Link2,
  Loader2,
  Lock,
  Plus,
  RefreshCw,
  Search,
  Sparkles,
  Trash2,
  Upload,
  X,
} from "lucide-react";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { ApiError, apiClient } from "../api/client";
import type {
  ConfusionRule,
  ConfusionRuleKind,
  CorpusDataFormat,
  CorpusDocument,
  CorpusKind,
  IngestDocumentResult,
  IssueSeverity,
  LexiconTag,
  LexiconTerm,
  MinedTermPreview,
  TermCollocation,
  TermType,
} from "../api/types";

type CorpusTab = "tags" | "terms" | "confusions" | "collocations" | "documents";

interface IngestPreviewState {
  tagId: string;
  ingestedCount: number;
  duplicateCount: number;
  results: IngestDocumentResult[];
  minedTerms: MinedTermPreview[];
}

interface ImportModalState {
  kind: CorpusKind;
  format: CorpusDataFormat;
  tagId: string;
  content: string;
}

const TERM_TYPE_LABELS: Record<TermType, string> = {
  auto_mined: "语料挖掘",
  manual_standard: "人工标准词",
  whitelist: "白名单",
};

const CONFUSION_KIND_LABELS: Record<ConfusionRuleKind, string> = {
  typo: "错别字",
  confused_concept: "易混概念",
  deprecated_term: "弃用术语",
};

const SEVERITY_LABELS: Record<IssueSeverity, string> = {
  error: "错误",
  warning: "警告",
  info: "建议",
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

export function CorpusLexiconPage() {
  const [activeTab, setActiveTab] = useState<CorpusTab>("tags");

  const [tags, setTags] = useState<LexiconTag[]>([]);
  const [terms, setTerms] = useState<LexiconTerm[]>([]);
  const [confusions, setConfusions] = useState<ConfusionRule[]>([]);
  const [collocations, setCollocations] = useState<TermCollocation[]>([]);
  const [documents, setDocuments] = useState<CorpusDocument[]>([]);

  const [loading, setLoading] = useState(true);
  const [notice, setNotice] = useState<{ kind: "info" | "error"; text: string } | null>(null);

  // Historical report ingestion state
  const [ingestTagId, setIngestTagId] = useState("global");
  const [ingestMinFreq, setIngestMinFreq] = useState(2);
  const [ingesting, setIngesting] = useState(false);
  const [ingestPreview, setIngestPreview] = useState<IngestPreviewState | null>(null);
  const [removingMinedTerm, setRemovingMinedTerm] = useState<string | null>(null);
  const ingestFileInputRef = useRef<HTMLInputElement | null>(null);

  // Tab 1: Tags creation
  const [newTagName, setNewTagName] = useState("");
  const [newTagDesc, setNewTagDesc] = useState("");
  const [creatingTag, setCreatingTag] = useState(false);
  const [deletingTagId, setDeletingTagId] = useState<string | null>(null);

  // Tab 2: Terms filters & create form
  const [termTagFilter, setTermTagFilter] = useState("");
  const [termTypeFilter, setTermTypeFilter] = useState("");
  const [termQuery, setTermQuery] = useState("");
  const [termText, setTermText] = useState("");
  const [termType, setTermType] = useState<TermType>("manual_standard");
  const [termTagId, setTermTagId] = useState("global");
  const [termNote, setTermNote] = useState("");
  const [savingTerm, setSavingTerm] = useState(false);

  // Tab 3: Confusions filters & create/edit form
  const [confTagFilter, setConfTagFilter] = useState("");
  const [confKindFilter, setConfKindFilter] = useState("");
  const [confQuery, setConfQuery] = useState("");
  const [editingConfId, setEditingConfId] = useState<string | null>(null);
  const [editingConfSource, setEditingConfSource] =
    useState<ConfusionRule["source"]>("manual");
  const [editingConfIsActive, setEditingConfIsActive] = useState(true);
  const [confWrong, setConfWrong] = useState("");
  const [confCanonical, setConfCanonical] = useState("");
  const [confKind, setConfKind] = useState<ConfusionRuleKind>("typo");
  const [confKeywords, setConfKeywords] = useState("");
  const [confExplanation, setConfExplanation] = useState("");
  const [confSeverity, setConfSeverity] = useState<IssueSeverity>("warning");
  const [confTagId, setConfTagId] = useState("global");
  const [savingConf, setSavingConf] = useState(false);

  // Tab 4: Collocations filters
  const [collocTagFilter, setCollocTagFilter] = useState("");
  const [collocQuery, setCollocQuery] = useState("");

  // Tab 5: Documents filter
  const [docTagFilter, setDocTagFilter] = useState("");

  // Import/Export modal state
  const [importModal, setImportModal] = useState<ImportModalState | null>(null);
  const [importing, setImporting] = useState(false);
  const [exporting, setExporting] = useState(false);
  const importFileInputRef = useRef<HTMLInputElement | null>(null);

  const tagNameMap = useMemo(() => {
    const map: Record<string, string> = {};
    for (const tag of tags) {
      map[tag.id] = tag.name;
    }
    return map;
  }, [tags]);

  const loadTerms = useCallback(
    async (overrides?: { tag_id?: string; term_type?: string; q?: string }) => {
      const data = await apiClient.listTerms({
        tag_id: (overrides?.tag_id ?? termTagFilter) || undefined,
        term_type: (overrides?.term_type ?? termTypeFilter) || undefined,
        q: (overrides?.q ?? termQuery).trim() || undefined,
      });
      setTerms(data);
      return data;
    },
    [termTagFilter, termTypeFilter, termQuery]
  );

  const loadConfusions = useCallback(
    async (overrides?: { tag_id?: string; rule_kind?: string; q?: string }) => {
      const data = await apiClient.listConfusions({
        tag_id: (overrides?.tag_id ?? confTagFilter) || undefined,
        rule_kind: (overrides?.rule_kind ?? confKindFilter) || undefined,
        q: (overrides?.q ?? confQuery).trim() || undefined,
      });
      setConfusions(data);
      return data;
    },
    [confTagFilter, confKindFilter, confQuery]
  );

  const loadCollocations = useCallback(
    async (overrideTagId?: string) => {
      const data = await apiClient.listCollocations({
        tag_id: (overrideTagId ?? collocTagFilter) || undefined,
        limit: 200,
      });
      setCollocations(data);
      return data;
    },
    [collocTagFilter]
  );

  const loadDocuments = useCallback(
    async (overrideTagId?: string) => {
      const data = await apiClient.listCorpusDocuments(
        (overrideTagId ?? docTagFilter) || undefined
      );
      setDocuments(data);
      return data;
    },
    [docTagFilter]
  );

  const loadAll = useCallback(async () => {
    setLoading(true);
    try {
      const [loadedTags, loadedTerms, loadedConfs, loadedCollocs, loadedDocs] =
        await Promise.all([
          apiClient.listTags(),
          apiClient.listTerms({
            tag_id: termTagFilter || undefined,
            term_type: termTypeFilter || undefined,
            q: termQuery.trim() || undefined,
          }),
          apiClient.listConfusions({
            tag_id: confTagFilter || undefined,
            rule_kind: confKindFilter || undefined,
            q: confQuery.trim() || undefined,
          }),
          apiClient.listCollocations({
            tag_id: collocTagFilter || undefined,
            limit: 200,
          }),
          apiClient.listCorpusDocuments(docTagFilter || undefined),
        ]);
      setTags(loadedTags);
      setTerms(loadedTerms);
      setConfusions(loadedConfs);
      setCollocations(loadedCollocs);
      setDocuments(loadedDocs);
    } catch (err) {
      setNotice({ kind: "error", text: `加载语料与词库数据失败：${formatError(err)}` });
    } finally {
      setLoading(false);
    }
  }, [
    termTagFilter,
    termTypeFilter,
    termQuery,
    confTagFilter,
    confKindFilter,
    confQuery,
    collocTagFilter,
    docTagFilter,
  ]);

  useEffect(() => {
    let active = true;
    setLoading(true);
    Promise.all([
      apiClient.listTags(),
      apiClient.listTerms(),
      apiClient.listConfusions(),
      apiClient.listCollocations({ limit: 200 }),
      apiClient.listCorpusDocuments(),
    ])
      .then(([loadedTags, loadedTerms, loadedConfs, loadedCollocs, loadedDocs]) => {
        if (!active) return;
        setTags(loadedTags);
        setTerms(loadedTerms);
        setConfusions(loadedConfs);
        setCollocations(loadedCollocs);
        setDocuments(loadedDocs);
      })
      .catch((err) => {
        if (!active) return;
        setNotice({ kind: "error", text: `加载语料与词库数据失败：${formatError(err)}` });
      })
      .finally(() => {
        if (active) setLoading(false);
      });
    return () => {
      active = false;
    };
  }, []);

  const handleIngestFiles = async (fileList: FileList | null) => {
    if (!fileList || fileList.length === 0) return;
    const files = Array.from(fileList);
    setIngesting(true);
    setNotice(null);
    try {
      const resp = await apiClient.ingestCorpus(files, {
        tag_id: ingestTagId,
        min_freq: Math.max(1, ingestMinFreq),
      });
      await Promise.all([loadTerms(), loadCollocations(), loadDocuments()]);
      setIngestPreview({
        tagId: resp.tag_id,
        ingestedCount: resp.ingested_count,
        duplicateCount: resp.duplicate_count,
        results: resp.results,
        minedTerms: resp.mined_terms,
      });
      setNotice({
        kind: "info",
        text: `历史报告投喂完成：成功入库 ${resp.ingested_count} 份${
          resp.duplicate_count > 0 ? `，跳过重复 ${resp.duplicate_count} 份` : ""
        }，新发现 ${resp.mined_terms.length} 个高频术语。`,
      });
    } catch (err) {
      setNotice({ kind: "error", text: `历史报告入库失败：${formatError(err)}` });
    } finally {
      setIngesting(false);
      if (ingestFileInputRef.current) {
        ingestFileInputRef.current.value = "";
      }
    }
  };

  const handleRemoveMinedNoiseTerm = async (mined: MinedTermPreview) => {
    if (!ingestPreview) return;
    setRemovingMinedTerm(mined.term);
    setNotice(null);
    try {
      let target = terms.find(
        (t) => t.term === mined.term && t.tag_id === ingestPreview.tagId
      );

      if (!target) {
        const fetched = await apiClient.listTerms({
          tag_id: ingestPreview.tagId,
          q: mined.term,
        });
        target = fetched.find(
          (t) => t.term === mined.term && t.tag_id === ingestPreview.tagId
        );
      }

      if (target) {
        await apiClient.deleteTerm(target.id);
        setTerms((prev) => prev.filter((item) => item.id !== target!.id));
      } else {
        await apiClient.upsertTerm({
          term: mined.term,
          term_type: "auto_mined",
          frequency: mined.frequency,
          tag_id: ingestPreview.tagId,
          is_active: false,
        });
      }

      setIngestPreview((prev) =>
        prev
          ? {
              ...prev,
              minedTerms: prev.minedTerms.filter((item) => item.term !== mined.term),
            }
          : null
      );
    } catch (err) {
      setNotice({ kind: "error", text: `剔除噪声词失败：${formatError(err)}` });
    } finally {
      setRemovingMinedTerm(null);
    }
  };

  const handleConfirmAllMinedTerms = async () => {
    if (!ingestPreview) return;
    const retainedCount = ingestPreview.minedTerms.length;
    setIngestPreview(null);
    setNotice({
      kind: "info",
      text: `已启用并保留 ${retainedCount} 个新发现高频术语。`,
    });
    try {
      await loadTerms();
    } catch {
      // Terms list already refreshed after ingest.
    }
  };

  // Tab 1 actions
  const handleCreateTag = async (e: React.FormEvent) => {
    e.preventDefault();
    const trimmed = newTagName.trim();
    if (!trimmed) {
      setNotice({ kind: "error", text: "请输入词库分组名称" });
      return;
    }
    setCreatingTag(true);
    setNotice(null);
    try {
      const created = await apiClient.createTag({
        name: trimmed,
        description: newTagDesc.trim(),
      });
      setTags((prev) => [...prev, created]);
      setNewTagName("");
      setNewTagDesc("");
      setNotice({ kind: "info", text: `已新建词库分组“${created.name}”。` });
    } catch (err) {
      setNotice({ kind: "error", text: `创建词库分组失败：${formatError(err)}` });
    } finally {
      setCreatingTag(false);
    }
  };

  const handleDeleteTag = async (tag: LexiconTag) => {
    if (tag.is_builtin_global || tag.id === "global") return;
    setDeletingTagId(tag.id);
    setNotice(null);
    try {
      await apiClient.deleteTag(tag.id);
      setTags((prev) => prev.filter((item) => item.id !== tag.id));
      const nextTermTag = termTagFilter === tag.id ? "" : termTagFilter;
      const nextConfTag = confTagFilter === tag.id ? "" : confTagFilter;
      const nextCollocTag = collocTagFilter === tag.id ? "" : collocTagFilter;
      const nextDocTag = docTagFilter === tag.id ? "" : docTagFilter;
      if (ingestTagId === tag.id) setIngestTagId("global");
      if (termTagFilter === tag.id) setTermTagFilter("");
      if (confTagFilter === tag.id) setConfTagFilter("");
      if (collocTagFilter === tag.id) setCollocTagFilter("");
      if (docTagFilter === tag.id) setDocTagFilter("");
      if (termTagId === tag.id) setTermTagId("global");
      if (confTagId === tag.id) setConfTagId("global");
      await Promise.all([
        loadTerms({ tag_id: nextTermTag }),
        loadConfusions({ tag_id: nextConfTag }),
        loadCollocations(nextCollocTag),
        loadDocuments(nextDocTag),
      ]);
      setNotice({ kind: "info", text: `已删除词库分组“${tag.name}”。` });
    } catch (err) {
      setNotice({ kind: "error", text: `删除词库分组失败：${formatError(err)}` });
    } finally {
      setDeletingTagId(null);
    }
  };

  // Tab 2 actions
  const handleFilterTerms = async (overrides?: {
    tag_id?: string;
    term_type?: string;
    q?: string;
  }) => {
    setNotice(null);
    try {
      await loadTerms(overrides);
    } catch (err) {
      setNotice({ kind: "error", text: `查询术语失败：${formatError(err)}` });
    }
  };

  const handleCreateTerm = async (e: React.FormEvent) => {
    e.preventDefault();
    const clean = termText.trim();
    if (!clean) {
      setNotice({ kind: "error", text: "请输入术语名称" });
      return;
    }
    setSavingTerm(true);
    setNotice(null);
    try {
      await apiClient.upsertTerm({
        term: clean,
        term_type: termType,
        tag_id: termTagId,
        note: termNote.trim(),
        is_active: true,
      });
      setTermText("");
      setTermNote("");
      await loadTerms();
      setNotice({ kind: "info", text: `已保存术语“${clean}”。` });
    } catch (err) {
      setNotice({ kind: "error", text: `保存术语失败：${formatError(err)}` });
    } finally {
      setSavingTerm(false);
    }
  };

  const handleToggleTermActive = async (item: LexiconTerm) => {
    setNotice(null);
    try {
      const updated = await apiClient.upsertTerm({
        term: item.term,
        term_type: item.term_type,
        frequency: item.frequency,
        doc_frequency: item.doc_frequency,
        tag_id: item.tag_id,
        note: item.note,
        is_active: !item.is_active,
        pinyin_full: item.pinyin_full || null,
        pinyin_initials: item.pinyin_initials || null,
      });
      setTerms((prev) => prev.map((t) => (t.id === item.id ? updated : t)));
    } catch (err) {
      setNotice({ kind: "error", text: `更新术语状态失败：${formatError(err)}` });
    }
  };

  const handleDeleteTerm = async (item: LexiconTerm) => {
    setNotice(null);
    try {
      await apiClient.deleteTerm(item.id);
      setTerms((prev) => prev.filter((t) => t.id !== item.id));
      setNotice({ kind: "info", text: `已删除术语“${item.term}”。` });
    } catch (err) {
      setNotice({ kind: "error", text: `删除术语失败：${formatError(err)}` });
    }
  };

  // Tab 3 actions
  const handleFilterConfusions = async (overrides?: {
    tag_id?: string;
    rule_kind?: string;
    q?: string;
  }) => {
    setNotice(null);
    try {
      await loadConfusions(overrides);
    } catch (err) {
      setNotice({ kind: "error", text: `查询易错词规则失败：${formatError(err)}` });
    }
  };

  const resetConfusionForm = () => {
    setEditingConfId(null);
    setEditingConfSource("manual");
    setEditingConfIsActive(true);
    setConfWrong("");
    setConfCanonical("");
    setConfKind("typo");
    setConfKeywords("");
    setConfExplanation("");
    setConfSeverity("warning");
    setConfTagId("global");
  };

  const handleSaveConfusion = async (e: React.FormEvent) => {
    e.preventDefault();
    const cleanWrong = confWrong.trim();
    if (!cleanWrong) {
      setNotice({ kind: "error", text: "请输入错误或易混写法" });
      return;
    }
    setSavingConf(true);
    setNotice(null);
    try {
      const keywords = confKeywords
        .split(/[,，|、\s]+/)
        .map((s) => s.trim())
        .filter(Boolean);
      const existingRule = editingConfId
        ? confusions.find((r) => r.id === editingConfId)
        : undefined;
      const preservedSource: ConfusionRule["source"] = existingRule
        ? existingRule.source
        : editingConfId
          ? editingConfSource
          : "manual";
      const preservedIsActive = existingRule
        ? existingRule.is_active
        : editingConfId
          ? editingConfIsActive
          : true;

      await apiClient.upsertConfusion({
        rule_id: editingConfId,
        wrong_text: cleanWrong,
        canonical_text: confCanonical.trim(),
        rule_kind: confKind,
        context_keywords: keywords,
        explanation: confExplanation.trim(),
        severity: confSeverity,
        tag_id: confTagId,
        source: preservedSource,
        is_active: preservedIsActive,
      });
      resetConfusionForm();
      await loadConfusions();
      setNotice({ kind: "info", text: `已保存易错词/易混概念规则“${cleanWrong}”。` });
    } catch (err) {
      setNotice({ kind: "error", text: `保存易错词规则失败：${formatError(err)}` });
    } finally {
      setSavingConf(false);
    }
  };

  const handleStartEditConfusion = (rule: ConfusionRule) => {
    setEditingConfId(rule.id);
    setEditingConfSource(rule.source);
    setEditingConfIsActive(rule.is_active);
    setConfWrong(rule.wrong_text);
    setConfCanonical(rule.canonical_text);
    setConfKind(rule.rule_kind);
    setConfKeywords(rule.context_keywords.join(", "));
    setConfExplanation(rule.explanation);
    setConfSeverity(rule.severity);
    setConfTagId(rule.tag_id);
  };

  const handleToggleConfusionActive = async (rule: ConfusionRule) => {
    setNotice(null);
    try {
      const updated = await apiClient.upsertConfusion({
        rule_id: rule.id,
        wrong_text: rule.wrong_text,
        canonical_text: rule.canonical_text,
        rule_kind: rule.rule_kind,
        context_keywords: rule.context_keywords,
        explanation: rule.explanation,
        severity: rule.severity,
        tag_id: rule.tag_id,
        source: rule.source,
        is_active: !rule.is_active,
      });
      setConfusions((prev) => prev.map((r) => (r.id === rule.id ? updated : r)));
    } catch (err) {
      setNotice({ kind: "error", text: `更新规则状态失败：${formatError(err)}` });
    }
  };

  const handleDeleteConfusion = async (rule: ConfusionRule) => {
    setNotice(null);
    try {
      await apiClient.deleteConfusion(rule.id);
      setConfusions((prev) => prev.filter((r) => r.id !== rule.id));
      if (editingConfId === rule.id) {
        resetConfusionForm();
      }
      setNotice({ kind: "info", text: `已删除规则“${rule.wrong_text}”。` });
    } catch (err) {
      setNotice({ kind: "error", text: `删除规则失败：${formatError(err)}` });
    }
  };

  // Import / Export handlers
  const handleExport = async (kind: CorpusKind, format: CorpusDataFormat) => {
    setExporting(true);
    setNotice(null);
    try {
      const tagId = kind === "terms" ? termTagFilter || undefined : confTagFilter || undefined;
      const { blob, filename } = await apiClient.exportCorpus({ kind, format, tag_id: tagId });
      triggerBlobDownload(blob, filename);
      setNotice({ kind: "info", text: `已导出 ${filename}` });
    } catch (err) {
      setNotice({ kind: "error", text: `导出失败：${formatError(err)}` });
    } finally {
      setExporting(false);
    }
  };

  const handleImportSubmit = async () => {
    if (!importModal) return;
    const trimmed = importModal.content.trim();
    if (!trimmed) {
      setNotice({ kind: "error", text: "请粘贴 CSV / JSON 数据或选择本地文件导入" });
      return;
    }
    setImporting(true);
    setNotice(null);
    try {
      const resp = await apiClient.importCorpusJson({
        kind: importModal.kind,
        format: importModal.format,
        tag_id: importModal.tagId,
        content: trimmed,
      });
      if (importModal.kind === "terms") {
        await loadTerms();
      } else {
        await loadConfusions();
      }
      setImportModal(null);
      setNotice({
        kind: "info",
        text: `成功导入 ${resp.imported_count} 条${resp.kind === "terms" ? "术语" : "易错词规则"}。`,
      });
    } catch (err) {
      setNotice({ kind: "error", text: `批量导入失败：${formatError(err)}` });
    } finally {
      setImporting(false);
    }
  };

  const handleImportFileChange = async (file: File | undefined) => {
    if (!file || !importModal) return;
    setImporting(true);
    setNotice(null);
    try {
      const lowerName = file.name.toLowerCase();
      const detectedFormat: CorpusDataFormat = lowerName.endsWith(".json")
        ? "json"
        : lowerName.endsWith(".csv")
          ? "csv"
          : importModal.format;
      const resp = await apiClient.importCorpusFile(file, {
        kind: importModal.kind,
        format: detectedFormat,
        tag_id: importModal.tagId,
      });
      if (importModal.kind === "terms") {
        await loadTerms();
      } else {
        await loadConfusions();
      }
      setImportModal(null);
      setNotice({
        kind: "info",
        text: `已从文件导入 ${resp.imported_count} 条${resp.kind === "terms" ? "术语" : "易错词规则"}。`,
      });
    } catch (err) {
      setNotice({ kind: "error", text: `文件导入失败：${formatError(err)}` });
    } finally {
      setImporting(false);
      if (importFileInputRef.current) {
        importFileInputRef.current.value = "";
      }
    }
  };

  const visibleCollocations = useMemo(() => {
    const q = collocQuery.trim().toLowerCase();
    if (!q) return collocations;
    return collocations.filter(
      (item) =>
        item.left_term.toLowerCase().includes(q) || item.right_term.toLowerCase().includes(q)
    );
  }, [collocations, collocQuery]);

  const tabItems: Array<{
    id: CorpusTab;
    label: string;
    count: number;
    icon: typeof FolderKanban;
  }> = [
    { id: "tags", label: "词库分组", count: tags.length, icon: FolderKanban },
    { id: "terms", label: "专业术语与白名单", count: terms.length, icon: BookOpen },
    { id: "confusions", label: "易错词与易混概念表", count: confusions.length, icon: Sparkles },
    { id: "collocations", label: "高频搭配统计", count: collocations.length, icon: Link2 },
    { id: "documents", label: "已入库历史报告", count: documents.length, icon: FileArchive },
  ];

  return (
    <div className="mx-auto max-w-7xl space-y-5 px-4 py-5 sm:px-6">
      {/* Top Hero: Historical Report Feeding */}
      <section className="rounded-xl border border-slate-200 bg-white p-5 shadow-xs">
        <div className="flex flex-col gap-4 lg:flex-row lg:items-center lg:justify-between">
          <div>
            <div className="flex items-center gap-2">
              <div className="flex h-8 w-8 items-center justify-center rounded-lg bg-blue-50 text-blue-600">
                <FileUp className="h-4 w-4" />
              </div>
              <h1 className="text-base font-semibold text-slate-900">
                投喂历史报告 · 自动构建行业专业词库
              </h1>
            </div>
            <p className="mt-1.5 text-xs leading-relaxed text-slate-500">
              批量上传已定稿的 <span className="font-mono text-slate-700">.docx / .md / .txt / .pdf</span>{" "}
              历史技术报告，系统将自动提取高频专业术语、拼音索引与词组共现搭配，持续降低误报并提升离线校对精度。
            </p>
          </div>

          <div className="flex flex-wrap items-center gap-2.5">
            <label className="flex items-center gap-1.5 text-xs text-slate-600">
              <span>目标词库分组</span>
              <select
                aria-label="目标词库分组"
                value={ingestTagId}
                onChange={(e) => setIngestTagId(e.target.value)}
                disabled={ingesting}
                className="rounded-lg border border-slate-300 bg-slate-50 px-2.5 py-1.5 text-xs font-medium text-slate-800 focus:border-blue-500 focus:bg-white focus:outline-none"
              >
                {tags.length === 0 ? (
                  <option value="global">全局通用</option>
                ) : (
                  tags.map((tag) => (
                    <option key={tag.id} value={tag.id}>
                      {tag.name}
                    </option>
                  ))
                )}
              </select>
            </label>

            <label className="flex items-center gap-1.5 text-xs text-slate-600">
              <span>最低词频</span>
              <input
                aria-label="最低词频"
                type="number"
                min={1}
                max={20}
                value={ingestMinFreq}
                onChange={(e) => setIngestMinFreq(Math.max(1, Number(e.target.value) || 1))}
                disabled={ingesting}
                className="w-16 rounded-lg border border-slate-300 bg-slate-50 px-2 py-1.5 text-center text-xs font-medium text-slate-800 focus:border-blue-500 focus:bg-white focus:outline-none"
              />
            </label>

            <input
              ref={ingestFileInputRef}
              aria-label="选择历史报告文件"
              type="file"
              multiple
              accept=".docx,.md,.txt,.pdf"
              className="hidden"
              onChange={(e) => void handleIngestFiles(e.target.files)}
            />

            <button
              type="button"
              onClick={() => ingestFileInputRef.current?.click()}
              disabled={ingesting}
              className="inline-flex items-center gap-1.5 rounded-lg bg-blue-600 px-3.5 py-2 text-xs font-medium text-white shadow-xs hover:bg-blue-700 disabled:opacity-50"
            >
              {ingesting ? (
                <Loader2 className="h-3.5 w-3.5 animate-spin" />
              ) : (
                <Upload className="h-3.5 w-3.5" />
              )}
              {ingesting ? "正在挖掘术语..." : "投喂历史报告"}
            </button>

            <button
              type="button"
              onClick={() => void loadAll()}
              disabled={loading}
              className="inline-flex items-center gap-1 rounded-lg border border-slate-200 bg-white px-2.5 py-2 text-xs font-medium text-slate-600 hover:bg-slate-50 disabled:opacity-50"
            >
              <RefreshCw className={`h-3.5 w-3.5 ${loading ? "animate-spin" : ""}`} />
              刷新
            </button>
          </div>
        </div>
      </section>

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

      {/* 5-Tab Workspace Card */}
      <section className="overflow-hidden rounded-xl border border-slate-200 bg-white shadow-xs">
        <div
          role="tablist"
          aria-label="历史语料与词库分类"
          className="flex flex-wrap items-center gap-1 border-b border-slate-200 bg-slate-50/80 px-3 pt-2"
        >
          {tabItems.map((tab) => {
            const Icon = tab.icon;
            const selected = activeTab === tab.id;
            return (
              <button
                key={tab.id}
                type="button"
                role="tab"
                aria-selected={selected}
                onClick={() => setActiveTab(tab.id)}
                className={`inline-flex items-center gap-1.5 rounded-t-lg border-b-2 px-3.5 py-2.5 text-xs font-medium transition-colors ${
                  selected
                    ? "border-blue-600 bg-white text-blue-700"
                    : "border-transparent text-slate-600 hover:bg-slate-100/70 hover:text-slate-900"
                }`}
              >
                <Icon className="h-3.5 w-3.5" />
                <span>{tab.label}</span>
                <span
                  className={`rounded-full px-1.5 py-0.5 text-[10px] font-semibold ${
                    selected ? "bg-blue-50 text-blue-700" : "bg-slate-200/70 text-slate-600"
                  }`}
                >
                  {tab.count}
                </span>
              </button>
            );
          })}
        </div>

        <div className="p-5">
          {/* TAB 1: 词库分组 */}
          {activeTab === "tags" && (
            <div className="space-y-5">
              <form
                onSubmit={(e) => void handleCreateTag(e)}
                className="grid gap-3 rounded-lg border border-slate-200 bg-slate-50/70 p-4 md:grid-cols-[1fr_1.5fr_auto]"
              >
                <div>
                  <label className="mb-1 block text-xs font-medium text-slate-700">
                    分组名称
                  </label>
                  <input
                    type="text"
                    aria-label="新词库分组名称"
                    value={newTagName}
                    onChange={(e) => setNewTagName(e.target.value)}
                    placeholder="如：电力工程、民航适航、军工通信"
                    className="w-full rounded-lg border border-slate-300 bg-white px-3 py-1.5 text-xs text-slate-800 focus:border-blue-500 focus:outline-none"
                  />
                </div>
                <div>
                  <label className="mb-1 block text-xs font-medium text-slate-700">
                    分组说明
                  </label>
                  <input
                    type="text"
                    aria-label="新词库分组说明"
                    value={newTagDesc}
                    onChange={(e) => setNewTagDesc(e.target.value)}
                    placeholder="说明适用项目或领域范围（选填）"
                    className="w-full rounded-lg border border-slate-300 bg-white px-3 py-1.5 text-xs text-slate-800 focus:border-blue-500 focus:outline-none"
                  />
                </div>
                <div className="flex items-end">
                  <button
                    type="submit"
                    disabled={creatingTag}
                    className="inline-flex items-center gap-1.5 rounded-lg bg-slate-900 px-3.5 py-1.5 text-xs font-medium text-white hover:bg-slate-800 disabled:opacity-50"
                  >
                    {creatingTag ? (
                      <Loader2 className="h-3.5 w-3.5 animate-spin" />
                    ) : (
                      <Plus className="h-3.5 w-3.5" />
                    )}
                    新建分组
                  </button>
                </div>
              </form>

              <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-3">
                {tags.map((tag) => {
                  const isProtected = tag.is_builtin_global || tag.id === "global";
                  return (
                    <div
                      key={tag.id}
                      className="flex flex-col justify-between rounded-lg border border-slate-200 bg-white p-4 transition-colors hover:border-slate-300"
                    >
                      <div>
                        <div className="flex items-center justify-between gap-2">
                          <h3 className="text-sm font-semibold text-slate-900">{tag.name}</h3>
                          {isProtected ? (
                            <span className="inline-flex items-center gap-1 rounded-full bg-slate-100 px-2 py-0.5 text-[11px] font-medium text-slate-600">
                              <Lock className="h-3 w-3" />
                              内置全局
                            </span>
                          ) : (
                            <span className="rounded bg-blue-50 px-2 py-0.5 font-mono text-[10px] text-blue-700">
                              {tag.id}
                            </span>
                          )}
                        </div>
                        <p className="mt-1.5 text-xs leading-relaxed text-slate-500">
                          {tag.description || "暂无分组说明"}
                        </p>
                      </div>

                      <div className="mt-4 flex items-center justify-between border-t border-slate-100 pt-2.5 text-[11px] text-slate-400">
                        <span>创建于 {formatDateTime(tag.created_at)}</span>
                        {isProtected ? (
                          <span className="text-slate-400">受保护不可删</span>
                        ) : (
                          <button
                            type="button"
                            disabled={deletingTagId === tag.id}
                            onClick={() => void handleDeleteTag(tag)}
                            className="inline-flex items-center gap-1 rounded px-2 py-1 text-rose-600 hover:bg-rose-50 disabled:opacity-50"
                          >
                            <Trash2 className="h-3 w-3" />
                            删除
                          </button>
                        )}
                      </div>
                    </div>
                  );
                })}
              </div>
            </div>
          )}

          {/* TAB 2: 专业术语与白名单 */}
          {activeTab === "terms" && (
            <div className="space-y-4">
              {/* Filter + Import/Export Bar */}
              <div className="flex flex-wrap items-center justify-between gap-2.5">
                <div className="flex flex-wrap items-center gap-2">
                  <select
                    aria-label="按分组筛选术语"
                    value={termTagFilter}
                    onChange={(e) => {
                      const val = e.target.value;
                      setTermTagFilter(val);
                      void handleFilterTerms({ tag_id: val });
                    }}
                    className="rounded-lg border border-slate-300 bg-white px-2.5 py-1.5 text-xs text-slate-700 focus:border-blue-500 focus:outline-none"
                  >
                    <option value="">全部分组</option>
                    {tags.map((t) => (
                      <option key={t.id} value={t.id}>
                        {t.name}
                      </option>
                    ))}
                  </select>

                  <select
                    aria-label="按类型筛选术语"
                    value={termTypeFilter}
                    onChange={(e) => {
                      const val = e.target.value;
                      setTermTypeFilter(val);
                      void handleFilterTerms({ term_type: val });
                    }}
                    className="rounded-lg border border-slate-300 bg-white px-2.5 py-1.5 text-xs text-slate-700 focus:border-blue-500 focus:outline-none"
                  >
                    <option value="">全部类型</option>
                    <option value="auto_mined">语料挖掘</option>
                    <option value="manual_standard">人工标准词</option>
                    <option value="whitelist">白名单</option>
                  </select>

                  <div className="relative">
                    <Search className="pointer-events-none absolute top-1/2 left-2.5 h-3.5 w-3.5 -translate-y-1/2 text-slate-400" />
                    <input
                      type="text"
                      aria-label="搜索术语"
                      value={termQuery}
                      onChange={(e) => setTermQuery(e.target.value)}
                      onKeyDown={(e) => {
                        if (e.key === "Enter") {
                          void handleFilterTerms();
                        }
                      }}
                      placeholder="搜索术语或拼音..."
                      className="w-48 rounded-lg border border-slate-300 bg-white py-1.5 pr-2.5 pl-8 text-xs text-slate-800 focus:border-blue-500 focus:outline-none"
                    />
                  </div>

                  <button
                    type="button"
                    onClick={() => void handleFilterTerms()}
                    className="rounded-lg border border-slate-300 bg-white px-3 py-1.5 text-xs font-medium text-slate-700 hover:bg-slate-50"
                  >
                    查询
                  </button>
                </div>

                <div className="flex flex-wrap items-center gap-1.5">
                  <button
                    type="button"
                    onClick={() =>
                      setImportModal({
                        kind: "terms",
                        format: "csv",
                        tagId: termTagFilter || "global",
                        content: "",
                      })
                    }
                    className="inline-flex items-center gap-1 rounded-lg border border-slate-300 bg-white px-2.5 py-1.5 text-xs font-medium text-slate-700 hover:bg-slate-50"
                  >
                    <Upload className="h-3.5 w-3.5" />
                    导入 CSV/JSON
                  </button>
                  <button
                    type="button"
                    disabled={exporting}
                    onClick={() => void handleExport("terms", "csv")}
                    className="inline-flex items-center gap-1 rounded-lg border border-slate-200 bg-slate-50 px-2.5 py-1.5 text-xs font-medium text-slate-700 hover:bg-slate-100 disabled:opacity-50"
                  >
                    <Download className="h-3.5 w-3.5" />
                    导出 CSV
                  </button>
                  <button
                    type="button"
                    disabled={exporting}
                    onClick={() => void handleExport("terms", "json")}
                    className="inline-flex items-center gap-1 rounded-lg border border-slate-200 bg-slate-50 px-2.5 py-1.5 text-xs font-medium text-slate-700 hover:bg-slate-100 disabled:opacity-50"
                  >
                    <Download className="h-3.5 w-3.5" />
                    导出 JSON
                  </button>
                </div>
              </div>

              {/* Manual Add Term Form */}
              <form
                onSubmit={(e) => void handleCreateTerm(e)}
                className="grid gap-2.5 rounded-lg border border-slate-200 bg-slate-50/70 p-3.5 md:grid-cols-[1.2fr_1fr_1fr_1.4fr_auto]"
              >
                <input
                  type="text"
                  aria-label="新增术语词条"
                  value={termText}
                  onChange={(e) => setTermText(e.target.value)}
                  placeholder="输入标准专业术语或白名单词"
                  className="rounded-lg border border-slate-300 bg-white px-2.5 py-1.5 text-xs text-slate-800 focus:border-blue-500 focus:outline-none"
                />
                <select
                  aria-label="术语类型"
                  value={termType}
                  onChange={(e) => setTermType(e.target.value as TermType)}
                  className="rounded-lg border border-slate-300 bg-white px-2.5 py-1.5 text-xs text-slate-700 focus:border-blue-500 focus:outline-none"
                >
                  <option value="manual_standard">人工标准词</option>
                  <option value="whitelist">白名单（免误报）</option>
                  <option value="auto_mined">语料挖掘</option>
                </select>
                <select
                  aria-label="术语所属分组"
                  value={termTagId}
                  onChange={(e) => setTermTagId(e.target.value)}
                  className="rounded-lg border border-slate-300 bg-white px-2.5 py-1.5 text-xs text-slate-700 focus:border-blue-500 focus:outline-none"
                >
                  {tags.map((t) => (
                    <option key={t.id} value={t.id}>
                      {t.name}
                    </option>
                  ))}
                </select>
                <input
                  type="text"
                  aria-label="术语备注"
                  value={termNote}
                  onChange={(e) => setTermNote(e.target.value)}
                  placeholder="备注说明（选填）"
                  className="rounded-lg border border-slate-300 bg-white px-2.5 py-1.5 text-xs text-slate-800 focus:border-blue-500 focus:outline-none"
                />
                <button
                  type="submit"
                  disabled={savingTerm}
                  className="inline-flex items-center justify-center gap-1 rounded-lg bg-blue-600 px-3 py-1.5 text-xs font-medium text-white hover:bg-blue-700 disabled:opacity-50"
                >
                  <Plus className="h-3.5 w-3.5" />
                  添加术语
                </button>
              </form>

              {/* Terms Table */}
              <div className="overflow-x-auto rounded-lg border border-slate-200">
                <table className="w-full border-collapse text-left text-xs">
                  <thead className="bg-slate-50 text-slate-600">
                    <tr>
                      <th className="border-b border-slate-200 px-3 py-2.5 font-medium">术语</th>
                      <th className="border-b border-slate-200 px-3 py-2.5 font-medium">拼音索引</th>
                      <th className="border-b border-slate-200 px-3 py-2.5 font-medium">类型</th>
                      <th className="border-b border-slate-200 px-3 py-2.5 font-medium">词频 / 文档频</th>
                      <th className="border-b border-slate-200 px-3 py-2.5 font-medium">所属分组</th>
                      <th className="border-b border-slate-200 px-3 py-2.5 font-medium">备注</th>
                      <th className="border-b border-slate-200 px-3 py-2.5 font-medium">状态</th>
                      <th className="border-b border-slate-200 px-3 py-2.5 text-right font-medium">操作</th>
                    </tr>
                  </thead>
                  <tbody className="divide-y divide-slate-100">
                    {terms.length === 0 ? (
                      <tr>
                        <td colSpan={8} className="px-4 py-8 text-center text-slate-400">
                          暂无术语记录，可上传历史报告自动挖掘或手动添加。
                        </td>
                      </tr>
                    ) : (
                      terms.map((item) => (
                        <tr key={item.id} className="hover:bg-slate-50/70">
                          <td className="px-3 py-2.5 font-medium text-slate-900">{item.term}</td>
                          <td className="px-3 py-2.5 font-mono text-[11px] text-slate-500">
                            {item.pinyin_full}
                            {item.pinyin_initials ? ` (${item.pinyin_initials})` : ""}
                          </td>
                          <td className="px-3 py-2.5">
                            <span
                              className={`rounded-full px-2 py-0.5 text-[11px] font-medium ${
                                item.term_type === "whitelist"
                                  ? "bg-emerald-50 text-emerald-700"
                                  : item.term_type === "manual_standard"
                                    ? "bg-blue-50 text-blue-700"
                                    : "bg-slate-100 text-slate-600"
                              }`}
                            >
                              {TERM_TYPE_LABELS[item.term_type] ?? item.term_type}
                            </span>
                          </td>
                          <td className="px-3 py-2.5 font-mono text-slate-600">
                            {item.frequency} / {item.doc_frequency}
                          </td>
                          <td className="px-3 py-2.5 text-slate-600">
                            {tagNameMap[item.tag_id] ?? item.tag_id}
                          </td>
                          <td className="max-w-[180px] truncate px-3 py-2.5 text-slate-500">
                            {item.note || "-"}
                          </td>
                          <td className="px-3 py-2.5">
                            <button
                              type="button"
                              onClick={() => void handleToggleTermActive(item)}
                              className={`rounded-full px-2 py-0.5 text-[11px] font-medium ${
                                item.is_active
                                  ? "bg-emerald-50 text-emerald-700 hover:bg-emerald-100"
                                  : "bg-slate-100 text-slate-500 hover:bg-slate-200"
                              }`}
                            >
                              {item.is_active ? "已启用" : "已停用"}
                            </button>
                          </td>
                          <td className="px-3 py-2.5 text-right">
                            <button
                              type="button"
                              onClick={() => void handleDeleteTerm(item)}
                              className="inline-flex items-center gap-1 rounded px-2 py-1 text-rose-600 hover:bg-rose-50"
                            >
                              <Trash2 className="h-3 w-3" />
                              删除
                            </button>
                          </td>
                        </tr>
                      ))
                    )}
                  </tbody>
                </table>
              </div>
            </div>
          )}

          {/* TAB 3: 易错词与易混概念表 */}
          {activeTab === "confusions" && (
            <div className="space-y-4">
              <div className="flex flex-wrap items-center justify-between gap-2.5">
                <div className="flex flex-wrap items-center gap-2">
                  <select
                    aria-label="按分组筛选易错词"
                    value={confTagFilter}
                    onChange={(e) => {
                      const val = e.target.value;
                      setConfTagFilter(val);
                      void handleFilterConfusions({ tag_id: val });
                    }}
                    className="rounded-lg border border-slate-300 bg-white px-2.5 py-1.5 text-xs text-slate-700 focus:border-blue-500 focus:outline-none"
                  >
                    <option value="">全部分组</option>
                    {tags.map((t) => (
                      <option key={t.id} value={t.id}>
                        {t.name}
                      </option>
                    ))}
                  </select>

                  <select
                    aria-label="按类型筛选易错词"
                    value={confKindFilter}
                    onChange={(e) => {
                      const val = e.target.value;
                      setConfKindFilter(val);
                      void handleFilterConfusions({ rule_kind: val });
                    }}
                    className="rounded-lg border border-slate-300 bg-white px-2.5 py-1.5 text-xs text-slate-700 focus:border-blue-500 focus:outline-none"
                  >
                    <option value="">全部类型</option>
                    <option value="typo">错别字</option>
                    <option value="confused_concept">易混概念</option>
                    <option value="deprecated_term">弃用术语</option>
                  </select>

                  <div className="relative">
                    <Search className="pointer-events-none absolute top-1/2 left-2.5 h-3.5 w-3.5 -translate-y-1/2 text-slate-400" />
                    <input
                      type="text"
                      aria-label="搜索易错词规则"
                      value={confQuery}
                      onChange={(e) => setConfQuery(e.target.value)}
                      onKeyDown={(e) => {
                        if (e.key === "Enter") {
                          void handleFilterConfusions();
                        }
                      }}
                      placeholder="搜索错词或规范词..."
                      className="w-48 rounded-lg border border-slate-300 bg-white py-1.5 pr-2.5 pl-8 text-xs text-slate-800 focus:border-blue-500 focus:outline-none"
                    />
                  </div>

                  <button
                    type="button"
                    onClick={() => void handleFilterConfusions()}
                    className="rounded-lg border border-slate-300 bg-white px-3 py-1.5 text-xs font-medium text-slate-700 hover:bg-slate-50"
                  >
                    查询
                  </button>
                </div>

                <div className="flex flex-wrap items-center gap-1.5">
                  <button
                    type="button"
                    onClick={() =>
                      setImportModal({
                        kind: "confusions",
                        format: "csv",
                        tagId: confTagFilter || "global",
                        content: "",
                      })
                    }
                    className="inline-flex items-center gap-1 rounded-lg border border-slate-300 bg-white px-2.5 py-1.5 text-xs font-medium text-slate-700 hover:bg-slate-50"
                  >
                    <Upload className="h-3.5 w-3.5" />
                    导入 CSV/JSON
                  </button>
                  <button
                    type="button"
                    disabled={exporting}
                    onClick={() => void handleExport("confusions", "csv")}
                    className="inline-flex items-center gap-1 rounded-lg border border-slate-200 bg-slate-50 px-2.5 py-1.5 text-xs font-medium text-slate-700 hover:bg-slate-100 disabled:opacity-50"
                  >
                    <Download className="h-3.5 w-3.5" />
                    导出 CSV
                  </button>
                  <button
                    type="button"
                    disabled={exporting}
                    onClick={() => void handleExport("confusions", "json")}
                    className="inline-flex items-center gap-1 rounded-lg border border-slate-200 bg-slate-50 px-2.5 py-1.5 text-xs font-medium text-slate-700 hover:bg-slate-100 disabled:opacity-50"
                  >
                    <Download className="h-3.5 w-3.5" />
                    导出 JSON
                  </button>
                </div>
              </div>

              {/* Add / Edit Confusion Rule Form */}
              <form
                onSubmit={(e) => void handleSaveConfusion(e)}
                className="space-y-2.5 rounded-lg border border-slate-200 bg-slate-50/70 p-3.5"
              >
                <div className="grid gap-2.5 md:grid-cols-4">
                  <input
                    type="text"
                    aria-label="错误或易混写法"
                    value={confWrong}
                    onChange={(e) => setConfWrong(e.target.value)}
                    placeholder="错误/易混写法（如：组健）"
                    className="rounded-lg border border-slate-300 bg-white px-2.5 py-1.5 text-xs text-slate-800 focus:border-blue-500 focus:outline-none"
                  />
                  <input
                    type="text"
                    aria-label="规范写法"
                    value={confCanonical}
                    onChange={(e) => setConfCanonical(e.target.value)}
                    placeholder="规范建议词（如：组件）"
                    className="rounded-lg border border-slate-300 bg-white px-2.5 py-1.5 text-xs text-slate-800 focus:border-blue-500 focus:outline-none"
                  />
                  <select
                    aria-label="易错规则类型"
                    value={confKind}
                    onChange={(e) => setConfKind(e.target.value as ConfusionRuleKind)}
                    className="rounded-lg border border-slate-300 bg-white px-2.5 py-1.5 text-xs text-slate-700 focus:border-blue-500 focus:outline-none"
                  >
                    <option value="typo">错别字 (typo)</option>
                    <option value="confused_concept">易混概念 (confused_concept)</option>
                    <option value="deprecated_term">弃用术语 (deprecated_term)</option>
                  </select>
                  <select
                    aria-label="易错规则所属分组"
                    value={confTagId}
                    onChange={(e) => setConfTagId(e.target.value)}
                    className="rounded-lg border border-slate-300 bg-white px-2.5 py-1.5 text-xs text-slate-700 focus:border-blue-500 focus:outline-none"
                  >
                    {tags.map((t) => (
                      <option key={t.id} value={t.id}>
                        {t.name}
                      </option>
                    ))}
                  </select>
                </div>

                <div className="grid gap-2.5 md:grid-cols-[1.2fr_1.5fr_0.8fr_auto]">
                  <input
                    type="text"
                    aria-label="上下文触发词"
                    value={confKeywords}
                    onChange={(e) => setConfKeywords(e.target.value)}
                    placeholder="上下文关键词（逗号分隔，留空表示全文匹配）"
                    className="rounded-lg border border-slate-300 bg-white px-2.5 py-1.5 text-xs text-slate-800 focus:border-blue-500 focus:outline-none"
                  />
                  <input
                    type="text"
                    aria-label="规则说明"
                    value={confExplanation}
                    onChange={(e) => setConfExplanation(e.target.value)}
                    placeholder="修改理由 / 概念辨析说明"
                    className="rounded-lg border border-slate-300 bg-white px-2.5 py-1.5 text-xs text-slate-800 focus:border-blue-500 focus:outline-none"
                  />
                  <select
                    aria-label="严重级别"
                    value={confSeverity}
                    onChange={(e) => setConfSeverity(e.target.value as IssueSeverity)}
                    className="rounded-lg border border-slate-300 bg-white px-2.5 py-1.5 text-xs text-slate-700 focus:border-blue-500 focus:outline-none"
                  >
                    <option value="error">错误</option>
                    <option value="warning">警告</option>
                    <option value="info">建议</option>
                  </select>
                  <div className="flex items-center gap-1.5">
                    <button
                      type="submit"
                      disabled={savingConf}
                      className="inline-flex items-center gap-1 rounded-lg bg-blue-600 px-3 py-1.5 text-xs font-medium text-white hover:bg-blue-700 disabled:opacity-50"
                    >
                      <Plus className="h-3.5 w-3.5" />
                      {editingConfId ? "保存修改" : "添加规则"}
                    </button>
                    {editingConfId && (
                      <button
                        type="button"
                        onClick={resetConfusionForm}
                        className="rounded-lg border border-slate-300 bg-white px-2.5 py-1.5 text-xs text-slate-600 hover:bg-slate-50"
                      >
                        取消
                      </button>
                    )}
                  </div>
                </div>
              </form>

              <div className="overflow-x-auto rounded-lg border border-slate-200">
                <table className="w-full border-collapse text-left text-xs">
                  <thead className="bg-slate-50 text-slate-600">
                    <tr>
                      <th className="border-b border-slate-200 px-3 py-2.5 font-medium">错误/易混写法</th>
                      <th className="border-b border-slate-200 px-3 py-2.5 font-medium">规范写法</th>
                      <th className="border-b border-slate-200 px-3 py-2.5 font-medium">类型</th>
                      <th className="border-b border-slate-200 px-3 py-2.5 font-medium">上下文触发词</th>
                      <th className="border-b border-slate-200 px-3 py-2.5 font-medium">级别 / 来源</th>
                      <th className="border-b border-slate-200 px-3 py-2.5 font-medium">分组</th>
                      <th className="border-b border-slate-200 px-3 py-2.5 font-medium">状态</th>
                      <th className="border-b border-slate-200 px-3 py-2.5 text-right font-medium">操作</th>
                    </tr>
                  </thead>
                  <tbody className="divide-y divide-slate-100">
                    {confusions.length === 0 ? (
                      <tr>
                        <td colSpan={8} className="px-4 py-8 text-center text-slate-400">
                          暂无易错词或易混概念规则。
                        </td>
                      </tr>
                    ) : (
                      confusions.map((rule) => (
                        <tr key={rule.id} className="hover:bg-slate-50/70">
                          <td className="px-3 py-2.5 font-medium text-rose-700">
                            {rule.wrong_text}
                          </td>
                          <td className="px-3 py-2.5 font-medium text-emerald-700">
                            {rule.canonical_text || "（仅提示核对）"}
                          </td>
                          <td className="px-3 py-2.5">
                            <span className="rounded bg-violet-50 px-2 py-0.5 text-[11px] font-medium text-violet-700">
                              {CONFUSION_KIND_LABELS[rule.rule_kind] ?? rule.rule_kind}
                            </span>
                          </td>
                          <td className="px-3 py-2.5 text-slate-600">
                            {rule.context_keywords.length > 0
                              ? rule.context_keywords.join("、")
                              : "不限上下文"}
                          </td>
                          <td className="px-3 py-2.5">
                            <span
                              className={`mr-1 rounded px-1.5 py-0.5 text-[10px] font-medium ${
                                rule.severity === "error"
                                  ? "bg-rose-50 text-rose-700"
                                  : rule.severity === "warning"
                                    ? "bg-amber-50 text-amber-700"
                                    : "bg-slate-100 text-slate-600"
                              }`}
                            >
                              {SEVERITY_LABELS[rule.severity] ?? rule.severity}
                            </span>
                            <span className="text-[11px] text-slate-400">
                              {rule.source === "feedback" ? "审校反哺" : "人工录入"}
                            </span>
                          </td>
                          <td className="px-3 py-2.5 text-slate-600">
                            {tagNameMap[rule.tag_id] ?? rule.tag_id}
                          </td>
                          <td className="px-3 py-2.5">
                            <button
                              type="button"
                              onClick={() => void handleToggleConfusionActive(rule)}
                              className={`rounded-full px-2 py-0.5 text-[11px] font-medium ${
                                rule.is_active
                                  ? "bg-emerald-50 text-emerald-700 hover:bg-emerald-100"
                                  : "bg-slate-100 text-slate-500 hover:bg-slate-200"
                              }`}
                            >
                              {rule.is_active ? "已启用" : "已停用"}
                            </button>
                          </td>
                          <td className="px-3 py-2.5 text-right">
                            <div className="inline-flex items-center gap-1">
                              <button
                                type="button"
                                onClick={() => handleStartEditConfusion(rule)}
                                className="rounded px-2 py-1 text-slate-600 hover:bg-slate-100"
                              >
                                编辑
                              </button>
                              <button
                                type="button"
                                onClick={() => void handleDeleteConfusion(rule)}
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
          )}

          {/* TAB 4: 高频搭配统计 */}
          {activeTab === "collocations" && (
            <div className="space-y-4">
              <div className="flex flex-wrap items-center gap-2">
                <select
                  aria-label="按分组筛选高频搭配"
                  value={collocTagFilter}
                  onChange={(e) => {
                    const val = e.target.value;
                    setCollocTagFilter(val);
                    void loadCollocations(val);
                  }}
                  className="rounded-lg border border-slate-300 bg-white px-2.5 py-1.5 text-xs text-slate-700 focus:border-blue-500 focus:outline-none"
                >
                  <option value="">全部分组</option>
                  {tags.map((t) => (
                    <option key={t.id} value={t.id}>
                      {t.name}
                    </option>
                  ))}
                </select>
                <div className="relative">
                  <Search className="pointer-events-none absolute top-1/2 left-2.5 h-3.5 w-3.5 -translate-y-1/2 text-slate-400" />
                  <input
                    type="text"
                    aria-label="过滤高频搭配"
                    value={collocQuery}
                    onChange={(e) => setCollocQuery(e.target.value)}
                    placeholder="过滤左侧词或右侧词..."
                    className="w-52 rounded-lg border border-slate-300 bg-white py-1.5 pr-2.5 pl-8 text-xs text-slate-800 focus:border-blue-500 focus:outline-none"
                  />
                </div>
              </div>

              <div className="overflow-x-auto rounded-lg border border-slate-200">
                <table className="w-full border-collapse text-left text-xs">
                  <thead className="bg-slate-50 text-slate-600">
                    <tr>
                      <th className="border-b border-slate-200 px-3 py-2.5 font-medium">左侧词</th>
                      <th className="border-b border-slate-200 px-3 py-2.5 font-medium">右侧词</th>
                      <th className="border-b border-slate-200 px-3 py-2.5 font-medium">共现频次</th>
                      <th className="border-b border-slate-200 px-3 py-2.5 font-medium">所属分组</th>
                      <th className="border-b border-slate-200 px-3 py-2.5 font-medium">更新时间</th>
                    </tr>
                  </thead>
                  <tbody className="divide-y divide-slate-100">
                    {visibleCollocations.length === 0 ? (
                      <tr>
                        <td colSpan={5} className="px-4 py-8 text-center text-slate-400">
                          暂无高频搭配统计，请先投喂历史技术报告。
                        </td>
                      </tr>
                    ) : (
                      visibleCollocations.map((item) => (
                        <tr key={item.id} className="hover:bg-slate-50/70">
                          <td className="px-3 py-2.5 font-medium text-slate-900">
                            {item.left_term}
                          </td>
                          <td className="px-3 py-2.5 font-medium text-slate-900">
                            {item.right_term}
                          </td>
                          <td className="px-3 py-2.5">
                            <span className="rounded bg-blue-50 px-2 py-0.5 font-mono font-semibold text-blue-700">
                              {item.frequency}
                            </span>
                          </td>
                          <td className="px-3 py-2.5 text-slate-600">
                            {tagNameMap[item.tag_id] ?? item.tag_id}
                          </td>
                          <td className="px-3 py-2.5 text-slate-500">
                            {formatDateTime(item.updated_at)}
                          </td>
                        </tr>
                      ))
                    )}
                  </tbody>
                </table>
              </div>
            </div>
          )}

          {/* TAB 5: 已入库历史报告 */}
          {activeTab === "documents" && (
            <div className="space-y-4">
              <div className="flex flex-wrap items-center gap-2">
                <select
                  aria-label="按分组筛选历史报告"
                  value={docTagFilter}
                  onChange={(e) => {
                    const val = e.target.value;
                    setDocTagFilter(val);
                    void loadDocuments(val);
                  }}
                  className="rounded-lg border border-slate-300 bg-white px-2.5 py-1.5 text-xs text-slate-700 focus:border-blue-500 focus:outline-none"
                >
                  <option value="">全部分组</option>
                  {tags.map((t) => (
                    <option key={t.id} value={t.id}>
                      {t.name}
                    </option>
                  ))}
                </select>
              </div>

              <div className="overflow-x-auto rounded-lg border border-slate-200">
                <table className="w-full border-collapse text-left text-xs">
                  <thead className="bg-slate-50 text-slate-600">
                    <tr>
                      <th className="border-b border-slate-200 px-3 py-2.5 font-medium">文件名</th>
                      <th className="border-b border-slate-200 px-3 py-2.5 font-medium">所属分组</th>
                      <th className="border-b border-slate-200 px-3 py-2.5 font-medium">字符数</th>
                      <th className="border-b border-slate-200 px-3 py-2.5 font-medium">提取术语数</th>
                      <th className="border-b border-slate-200 px-3 py-2.5 font-medium">SHA-256 摘要</th>
                      <th className="border-b border-slate-200 px-3 py-2.5 font-medium">入库时间</th>
                    </tr>
                  </thead>
                  <tbody className="divide-y divide-slate-100">
                    {documents.length === 0 ? (
                      <tr>
                        <td colSpan={6} className="px-4 py-8 text-center text-slate-400">
                          暂未入库任何历史报告。
                        </td>
                      </tr>
                    ) : (
                      documents.map((doc) => (
                        <tr key={doc.id} className="hover:bg-slate-50/70">
                          <td className="px-3 py-2.5 font-medium text-slate-900">
                            {doc.filename}
                          </td>
                          <td className="px-3 py-2.5 text-slate-600">
                            {tagNameMap[doc.tag_id] ?? doc.tag_id}
                          </td>
                          <td className="px-3 py-2.5 font-mono text-slate-600">
                            {doc.char_count.toLocaleString()}
                          </td>
                          <td className="px-3 py-2.5 font-mono text-blue-700">
                            {doc.term_extracted_count}
                          </td>
                          <td
                            className="px-3 py-2.5 font-mono text-[11px] text-slate-500"
                            title={doc.file_hash_sha256}
                          >
                            {doc.file_hash_sha256.slice(0, 12)}…
                          </td>
                          <td className="px-3 py-2.5 text-slate-500">
                            {formatDateTime(doc.created_at)}
                          </td>
                        </tr>
                      ))
                    )}
                  </tbody>
                </table>
              </div>
            </div>
          )}
        </div>
      </section>

      {/* Mined Terms Preview Modal */}
      {ingestPreview && (
        <div
          className="fixed inset-0 z-50 flex items-center justify-center bg-slate-900/45 p-4 backdrop-blur-[1px]"
          role="dialog"
          aria-modal="true"
          aria-label="新发现高频术语预览"
        >
          <div className="flex max-h-[82vh] w-full max-w-3xl flex-col overflow-hidden rounded-xl border border-slate-200 bg-white shadow-2xl">
            <div className="flex items-center justify-between border-b border-slate-200 bg-slate-50 px-5 py-3.5">
              <div>
                <h2 className="text-base font-semibold text-slate-900">新发现高频术语预览</h2>
                <p className="mt-0.5 text-xs text-slate-500">
                  目标分组：{tagNameMap[ingestPreview.tagId] ?? ingestPreview.tagId} · 成功入库{" "}
                  {ingestPreview.ingestedCount} 份
                  {ingestPreview.duplicateCount > 0
                    ? `，重复跳过 ${ingestPreview.duplicateCount} 份`
                    : ""}
                </p>
              </div>
              <button
                type="button"
                aria-label="关闭预览"
                onClick={() => setIngestPreview(null)}
                className="rounded-md p-1.5 text-slate-500 hover:bg-slate-200/70"
              >
                <X className="h-4 w-4" />
              </button>
            </div>

            <div className="workbench-scroll flex-1 overflow-y-auto p-5">
              {ingestPreview.minedTerms.length === 0 ? (
                <div className="rounded-lg border border-slate-200 bg-slate-50 px-4 py-8 text-center text-xs text-slate-500">
                  本次上传未产生新的高频候选术语（可能为重复文档或未达到最低词频阈值）。
                </div>
              ) : (
                <div className="divide-y divide-slate-100 rounded-lg border border-slate-200">
                  {ingestPreview.minedTerms.map((mt) => (
                    <div
                      key={mt.term}
                      data-testid={`mined-term-${mt.term}`}
                      className="flex items-center justify-between gap-3 px-4 py-2.5 hover:bg-slate-50/70"
                    >
                      <div className="flex items-center gap-3">
                        <span className="text-sm font-medium text-slate-900">{mt.term}</span>
                        <span className="font-mono text-[11px] text-slate-400">
                          {mt.pinyin_full}
                        </span>
                        <span className="rounded-full bg-blue-50 px-2 py-0.5 font-mono text-[11px] font-medium text-blue-700">
                          频次 {mt.frequency}
                        </span>
                      </div>
                      <button
                        type="button"
                        disabled={removingMinedTerm === mt.term}
                        onClick={() => void handleRemoveMinedNoiseTerm(mt)}
                        className="inline-flex items-center gap-1 rounded-md border border-rose-200 bg-rose-50/70 px-2.5 py-1 text-xs font-medium text-rose-700 hover:bg-rose-100 disabled:opacity-50"
                      >
                        <Trash2 className="h-3 w-3" />
                        {removingMinedTerm === mt.term ? "剔除中..." : "剔除噪声词"}
                      </button>
                    </div>
                  ))}
                </div>
              )}
            </div>

            <div className="flex items-center justify-between border-t border-slate-200 bg-slate-50 px-5 py-3">
              <span className="text-xs text-slate-500">
                可逐条剔除无意义噪声词，剩余 {ingestPreview.minedTerms.length} 个术语将作为该分组专业词库生效
              </span>
              <button
                type="button"
                onClick={() => void handleConfirmAllMinedTerms()}
                className="rounded-lg bg-blue-600 px-4 py-1.5 text-xs font-medium text-white hover:bg-blue-700"
              >
                全部启用保留
              </button>
            </div>
          </div>
        </div>
      )}

      {/* Batch Import CSV/JSON Modal */}
      {importModal && (
        <div
          className="fixed inset-0 z-50 flex items-center justify-center bg-slate-900/45 p-4 backdrop-blur-[1px]"
          role="dialog"
          aria-modal="true"
          aria-label="批量导入词库数据"
        >
          <div className="flex w-full max-w-2xl flex-col overflow-hidden rounded-xl border border-slate-200 bg-white shadow-2xl">
            <div className="flex items-center justify-between border-b border-slate-200 bg-slate-50 px-5 py-3.5">
              <h2 className="text-base font-semibold text-slate-900">
                批量导入{importModal.kind === "terms" ? "专业术语与白名单" : "易错词与易混概念表"}
              </h2>
              <button
                type="button"
                aria-label="关闭导入弹窗"
                onClick={() => setImportModal(null)}
                className="rounded-md p-1.5 text-slate-500 hover:bg-slate-200/70"
              >
                <X className="h-4 w-4" />
              </button>
            </div>

            <div className="space-y-4 p-5">
              <div className="grid gap-3 sm:grid-cols-2">
                <label className="block text-xs text-slate-700">
                  <span className="mb-1 block font-medium">数据格式</span>
                  <select
                    aria-label="导入格式"
                    value={importModal.format}
                    onChange={(e) =>
                      setImportModal({
                        ...importModal,
                        format: e.target.value as CorpusDataFormat,
                      })
                    }
                    className="w-full rounded-lg border border-slate-300 bg-white px-2.5 py-1.5 text-xs"
                  >
                    <option value="csv">CSV</option>
                    <option value="json">JSON</option>
                  </select>
                </label>

                <label className="block text-xs text-slate-700">
                  <span className="mb-1 block font-medium">写入词库分组</span>
                  <select
                    aria-label="导入目标分组"
                    value={importModal.tagId}
                    onChange={(e) =>
                      setImportModal({ ...importModal, tagId: e.target.value })
                    }
                    className="w-full rounded-lg border border-slate-300 bg-white px-2.5 py-1.5 text-xs"
                  >
                    {tags.map((t) => (
                      <option key={t.id} value={t.id}>
                        {t.name}
                      </option>
                    ))}
                  </select>
                </label>
              </div>

              <div className="flex items-center justify-between rounded-lg border border-dashed border-slate-300 bg-slate-50 px-3.5 py-2.5 text-xs">
                <span className="text-slate-600">直接上传本地 UTF-8 编码的 .csv / .json 文件</span>
                <input
                  ref={importFileInputRef}
                  aria-label="选择批量导入文件"
                  type="file"
                  accept=".csv,.json,text/csv,application/json"
                  className="hidden"
                  onChange={(e) => void handleImportFileChange(e.target.files?.[0])}
                />
                <button
                  type="button"
                  disabled={importing}
                  onClick={() => importFileInputRef.current?.click()}
                  className="rounded-md border border-slate-300 bg-white px-3 py-1 font-medium text-slate-700 hover:bg-slate-100 disabled:opacity-50"
                >
                  选择文件导入
                </button>
              </div>

              <div>
                <label className="mb-1 block text-xs font-medium text-slate-700">
                  或粘贴 CSV / JSON 文本内容
                </label>
                <textarea
                  aria-label="批量导入文本内容"
                  rows={7}
                  value={importModal.content}
                  onChange={(e) =>
                    setImportModal({ ...importModal, content: e.target.value })
                  }
                  placeholder={
                    importModal.kind === "terms"
                      ? importModal.format === "csv"
                        ? "term,term_type,note\n绝缘配合,manual_standard,电力术语"
                        : '[{"term": "绝缘配合", "term_type": "manual_standard", "note": "电力术语"}]'
                      : importModal.format === "csv"
                        ? "wrong_text,canonical_text,rule_kind,severity,explanation\n组健,组件,typo,error,常见错别字"
                        : '[{"wrong_text": "组健", "canonical_text": "组件", "rule_kind": "typo", "severity": "error"}]'
                  }
                  className="w-full rounded-lg border border-slate-300 bg-white p-2.5 font-mono text-xs text-slate-800 focus:border-blue-500 focus:outline-none"
                />
              </div>
            </div>

            <div className="flex items-center justify-end gap-2 border-t border-slate-200 bg-slate-50 px-5 py-3">
              <button
                type="button"
                onClick={() => setImportModal(null)}
                className="rounded-lg border border-slate-300 bg-white px-3.5 py-1.5 text-xs font-medium text-slate-700 hover:bg-slate-100"
              >
                取消
              </button>
              <button
                type="button"
                disabled={importing}
                onClick={() => void handleImportSubmit()}
                className="rounded-lg bg-blue-600 px-4 py-1.5 text-xs font-medium text-white hover:bg-blue-700 disabled:opacity-50"
              >
                {importing ? "导入中..." : "确认导入"}
              </button>
            </div>
          </div>
        </div>
      )}
    </div>
  );
}
