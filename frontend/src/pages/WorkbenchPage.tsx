import { AlertCircle, FileUp, Loader2, Lock, ShieldCheck, X } from "lucide-react";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { ApiError, apiClient } from "../api/client";
import type {
  DesensitizePreviewResponse,
  DocumentBlock,
  DocumentViewMode,
  ExportMode,
  LexiconTag,
  LlmEndpoint,
  ReviewIssue,
  ReviewMode,
  ReviewProfile,
  RuntimeStatus,
  SessionDetail,
} from "../api/types";
import { DesensitizePreviewModal } from "../components/DesensitizePreviewModal";
import {
  DocumentPane,
  getDefaultViewMode,
  normalizeViewMode,
} from "../components/DocumentPane";
import { IssueListPane } from "../components/IssueListPane";
import { WorkbenchToolbar, type ReviewProgressState } from "../components/WorkbenchToolbar";

export interface WorkbenchPageProps {
  runtimeStatus: RuntimeStatus;
  activeSessionId: string | null;
  onSessionChange: (id: string) => void;
}

function formatError(err: unknown): string {
  if (err instanceof ApiError) {
    return err.detail;
  }
  if (err instanceof Error) {
    return err.message;
  }
  return "操作失败，请稍后重试";
}

function replaceBlockAndIssues(
  prev: SessionDetail,
  updatedBlock: DocumentBlock,
  updatedBlockIssues: ReviewIssue[],
  cursorInfo: { edit_cursor: number; can_undo: boolean; can_redo: boolean }
): SessionDetail {
  const nextBlocks = prev.blocks.map((blk) =>
    blk.block_id === updatedBlock.block_id ? updatedBlock : blk
  );
  const blockOrder = new Map<string, number>();
  for (const blk of nextBlocks) {
    blockOrder.set(blk.block_id, blk.order_index);
  }
  const retained = prev.issues.filter((iss) => iss.block_id !== updatedBlock.block_id);
  const nextIssues = [...retained, ...updatedBlockIssues].sort((a, b) => {
    const orderDiff = (blockOrder.get(a.block_id) ?? 0) - (blockOrder.get(b.block_id) ?? 0);
    if (orderDiff !== 0) return orderDiff;
    if (a.start_offset !== b.start_offset) return a.start_offset - b.start_offset;
    if (a.end_offset !== b.end_offset) return a.end_offset - b.end_offset;
    return a.issue_id.localeCompare(b.issue_id);
  });

  return {
    ...prev,
    blocks: nextBlocks,
    issues: nextIssues,
    edit_cursor: cursorInfo.edit_cursor,
    can_undo: cursorInfo.can_undo,
    can_redo: cursorInfo.can_redo,
  };
}

export function WorkbenchPage({
  runtimeStatus,
  activeSessionId,
  onSessionChange,
}: WorkbenchPageProps) {
  const [session, setSession] = useState<SessionDetail | null>(null);
  const [loadingSession, setLoadingSession] = useState(false);
  const [viewMode, setViewMode] = useState<DocumentViewMode>("simplified");

  const [profiles, setProfiles] = useState<ReviewProfile[]>([]);
  const [tags, setTags] = useState<LexiconTag[]>([]);
  const [endpoints, setEndpoints] = useState<LlmEndpoint[]>([]);

  const [selectedProfileId, setSelectedProfileId] = useState("default");
  const [mode, setMode] = useState<ReviewMode>("offline");
  const [selectedEndpointId, setSelectedEndpointId] = useState("");
  const [useDesensitize, setUseDesensitize] = useState(true);
  const [summaryCheck, setSummaryCheck] = useState(false);

  const [isUploading, setIsUploading] = useState(false);
  const [isReviewing, setIsReviewing] = useState(false);
  const [reviewProgress, setReviewProgress] = useState<ReviewProgressState | null>(null);
  const [isExporting, setIsExporting] = useState(false);
  const [isBatchAccepting, setIsBatchAccepting] = useState(false);

  const [busyIssueId, setBusyIssueId] = useState<string | null>(null);
  const [recheckingBlockId, setRecheckingBlockId] = useState<string | null>(null);
  const [savingBlockId, setSavingBlockId] = useState<string | null>(null);

  const [selectedIssueId, setSelectedIssueId] = useState<string | null>(null);
  const [pulsingBlockId, setPulsingBlockId] = useState<string | null>(null);

  const [notice, setNotice] = useState<{ kind: "error" | "info"; text: string } | null>(null);

  const [desensitizeModalOpen, setDesensitizeModalOpen] = useState(false);
  const [desensitizeLoading, setDesensitizeLoading] = useState(false);
  const [desensitizeError, setDesensitizeError] = useState<string | null>(null);
  const [desensitizePreview, setDesensitizePreview] =
    useState<DesensitizePreviewResponse | null>(null);

  const blockRefs = useRef<Record<string, HTMLElement | null>>({});
  const streamAbortRef = useRef<AbortController | null>(null);
  const pulseTimerRef = useRef<ReturnType<typeof setTimeout> | null>(null);
  const emptyFileInputRef = useRef<HTMLInputElement | null>(null);
  const sessionLoadSeqRef = useRef(0);
  const activeSessionIdRef = useRef<string | null>(activeSessionId);
  const offlineOnlyRef = useRef(runtimeStatus.offline_only);
  offlineOnlyRef.current = runtimeStatus.offline_only;

  // Enforce offline_only hard lock
  useEffect(() => {
    if (runtimeStatus.offline_only && mode !== "offline") {
      setMode("offline");
    }
  }, [runtimeStatus.offline_only, mode]);

  // Gracefully fall back if LibreOffice availability changes while viewing .docx in PDF mode
  const sessionFileFormat = session?.file_format ?? null;
  useEffect(() => {
    if (!sessionFileFormat) {
      return;
    }
    const normalized = normalizeViewMode(
      viewMode,
      sessionFileFormat,
      Boolean(runtimeStatus.libreoffice_available)
    );
    if (normalized !== viewMode) {
      setViewMode(normalized);
    }
  }, [sessionFileFormat, viewMode, runtimeStatus.libreoffice_available]);

  // Cleanup SSE stream & pulse timer on unmount
  useEffect(() => {
    return () => {
      activeSessionIdRef.current = null;
      sessionLoadSeqRef.current += 1;
      streamAbortRef.current?.abort();
      streamAbortRef.current = null;
      if (pulseTimerRef.current) {
        clearTimeout(pulseTimerRef.current);
        pulseTimerRef.current = null;
      }
    };
  }, []);

  // Load profiles, lexicon tags, and LLM endpoints
  useEffect(() => {
    let active = true;
    Promise.all([
      apiClient.listProfiles().catch(() => [] as ReviewProfile[]),
      apiClient.listTags().catch(() => [] as LexiconTag[]),
      apiClient.listEndpoints().catch(() => [] as LlmEndpoint[]),
    ]).then(([profs, loadedTags, eps]) => {
      if (!active) return;
      setProfiles(profs);
      setTags(loadedTags);
      setEndpoints(eps);
      const defaultEp = eps.find((e) => e.is_default);
      if (defaultEp) {
        setSelectedEndpointId((prev) => prev || defaultEp.id);
      }
    });
    return () => {
      active = false;
    };
  }, []);

  const loadSession = useCallback(async (sessionId: string) => {
    const seq = ++sessionLoadSeqRef.current;
    setLoadingSession(true);
    setNotice(null);
    try {
      const detail = await apiClient.getSession(sessionId);
      if (seq !== sessionLoadSeqRef.current || activeSessionIdRef.current !== sessionId) {
        return;
      }
      setSession(detail);
      setViewMode(getDefaultViewMode(detail.file_format));
      setSelectedProfileId(detail.profile_id || "default");
      setMode(offlineOnlyRef.current ? "offline" : detail.mode);
    } catch (err) {
      if (seq !== sessionLoadSeqRef.current || activeSessionIdRef.current !== sessionId) {
        return;
      }
      setNotice({ kind: "error", text: `加载会话失败：${formatError(err)}` });
    } finally {
      if (seq === sessionLoadSeqRef.current) {
        setLoadingSession(false);
      }
    }
  }, []);

  useEffect(() => {
    activeSessionIdRef.current = activeSessionId;
    sessionLoadSeqRef.current += 1;

    if (streamAbortRef.current) {
      streamAbortRef.current.abort();
      streamAbortRef.current = null;
    }
    if (pulseTimerRef.current) {
      clearTimeout(pulseTimerRef.current);
      pulseTimerRef.current = null;
    }

    // Reset all session-scoped UI state whenever activeSessionId changes
    setIsReviewing(false);
    setReviewProgress(null);
    setSelectedIssueId(null);
    setPulsingBlockId(null);
    setBusyIssueId(null);
    setRecheckingBlockId(null);
    setSavingBlockId(null);
    setIsBatchAccepting(false);
    setDesensitizeModalOpen(false);
    setDesensitizeLoading(false);
    setDesensitizeError(null);
    setDesensitizePreview(null);
    setNotice(null);

    if (!activeSessionId) {
      setLoadingSession(false);
      setSession(null);
      setViewMode("simplified");
      return;
    }

    setSession(null);
    void loadSession(activeSessionId);
  }, [activeSessionId, loadSession]);

  const blocksById = useMemo(() => {
    const map: Record<string, DocumentBlock> = {};
    if (session) {
      for (const blk of session.blocks) {
        map[blk.block_id] = blk;
      }
    }
    return map;
  }, [session]);

  const defaultTargetTagId = useMemo(() => {
    const profile = profiles.find((p) => p.id === selectedProfileId);
    return profile?.primary_tag_id || "global";
  }, [profiles, selectedProfileId]);

  const handleSelectIssue = useCallback((issue: ReviewIssue) => {
    setSelectedIssueId(issue.issue_id);
    const targetEl = blockRefs.current[issue.block_id];
    if (targetEl && typeof targetEl.scrollIntoView === "function") {
      targetEl.scrollIntoView({ behavior: "smooth", block: "center" });
    }
    setPulsingBlockId(issue.block_id);
    if (pulseTimerRef.current) {
      clearTimeout(pulseTimerRef.current);
    }
    pulseTimerRef.current = setTimeout(() => {
      setPulsingBlockId((current) => (current === issue.block_id ? null : current));
    }, 1350);
  }, []);

  const handleUploadFile = useCallback(
    async (file: File) => {
      if (isReviewing) return;
      setIsUploading(true);
      setNotice(null);
      setReviewProgress(null);
      try {
        const uploaded = await apiClient.uploadSession(file, selectedProfileId);
        activeSessionIdRef.current = uploaded.id;
        onSessionChange(uploaded.id);
        await loadSession(uploaded.id);
      } catch (err) {
        setNotice({ kind: "error", text: `上传失败：${formatError(err)}` });
      } finally {
        setIsUploading(false);
      }
    },
    [isReviewing, selectedProfileId, onSessionChange, loadSession]
  );

  const runStreamReview = useCallback(
    async (retryChunkIndices?: number[]) => {
      if (!session) return;
      const targetSessionId = session.id;
      const isRetry = Boolean(retryChunkIndices && retryChunkIndices.length > 0);
      const effectiveMode: ReviewMode = runtimeStatus.offline_only
        ? "offline"
        : isRetry
          ? "hybrid"
          : mode;

      streamAbortRef.current?.abort();
      const controller = new AbortController();
      streamAbortRef.current = controller;

      const isCurrentStream = () =>
        streamAbortRef.current === controller &&
        activeSessionIdRef.current === targetSessionId;

      setIsReviewing(true);
      setNotice(null);
      setReviewProgress({
        percent: 2,
        stage: isRetry ? "llm_retry" : "init",
        message: isRetry ? "正在重试失败的大模型分块..." : "正在初始化审校引擎...",
        status: "running",
      });

      let streamedDraftCount = 0;
      let streamHadError = false;
      let streamWasCancelled = false;

      try {
        await apiClient.streamReview(
          targetSessionId,
          {
            profile_id: selectedProfileId,
            mode: effectiveMode,
            endpoint_id:
              effectiveMode === "hybrid" && selectedEndpointId ? selectedEndpointId : null,
            use_desensitize: useDesensitize,
            summary_check: effectiveMode === "hybrid" ? summaryCheck : false,
            retry_chunk_indices: isRetry ? retryChunkIndices : null,
          },
          {
            onProgress: (ev) => {
              if (!isCurrentStream()) return;
              setReviewProgress({
                percent: ev.percent,
                stage: ev.stage,
                message: ev.message || `正在执行 ${ev.stage} (${ev.percent}%)`,
                status: "running",
              });
            },
            onIssues: (ev) => {
              if (!isCurrentStream()) return;
              streamedDraftCount += ev.issue_count ?? ev.issues?.length ?? 0;
              setReviewProgress((prev) => ({
                percent: prev?.percent ?? 50,
                stage: ev.stage,
                message: `实时检出 ${streamedDraftCount} 条候选问题...`,
                status: "running",
              }));
            },
            onChunkError: (ev) => {
              if (!isCurrentStream()) return;
              setNotice({
                kind: "error",
                text: `分块 #${ev.chunk_index} 审核失败：${ev.error}`,
              });
            },
            onCancelled: (ev) => {
              if (!isCurrentStream()) return;
              streamWasCancelled = true;
              setReviewProgress({
                percent: ev.percent,
                stage: "cancelled",
                message: "已停止审校",
                status: "cancelled",
              });
            },
            onDone: (ev) => {
              if (!isCurrentStream()) return;
              if (ev.cancelled || streamWasCancelled) {
                setReviewProgress((prev) => ({
                  percent: prev?.percent ?? 0,
                  stage: "cancelled",
                  message: "审校已取消",
                  status: "cancelled",
                }));
              } else if (streamHadError) {
                setReviewProgress((prev) => ({
                  percent: prev?.percent ?? 0,
                  stage: "error",
                  message: prev?.message || "审校过程中发生错误",
                  status: "error",
                }));
              } else {
                setReviewProgress({
                  percent: 100,
                  stage: "complete",
                  message:
                    ev.failed_chunks.length > 0
                      ? `审校完成（${ev.total_issues} 条问题，${ev.failed_chunks.length} 个分块失败可重试）`
                      : `审校完成，共 ${ev.total_issues} 条问题`,
                  status: "done",
                });
              }
            },
            onError: (ev) => {
              if (!isCurrentStream()) return;
              streamHadError = true;
              setReviewProgress((prev) => ({
                percent: prev?.percent ?? 0,
                stage: "error",
                message: ev.detail || "审校失败",
                status: "error",
              }));
              setNotice({ kind: "error", text: ev.detail });
            },
          },
          controller.signal
        );

        if (!isCurrentStream()) {
          return;
        }
        const refreshed = await apiClient.getSession(targetSessionId);
        if (activeSessionIdRef.current !== targetSessionId) {
          return;
        }
        setSession(refreshed);
      } catch (err) {
        if (activeSessionIdRef.current !== targetSessionId) {
          return;
        }
        if ((err as Error).name === "AbortError") {
          setReviewProgress((prev) => ({
            percent: prev?.percent ?? 0,
            stage: "cancelled",
            message: "审校已停止",
            status: "cancelled",
          }));
          try {
            const refreshed = await apiClient.getSession(targetSessionId);
            if (activeSessionIdRef.current !== targetSessionId) {
              return;
            }
            setSession(refreshed);
          } catch {
            // Ignore reload errors after abort.
          }
        } else {
          const errMsg = formatError(err);
          setReviewProgress((prev) => ({
            percent: prev?.percent ?? 0,
            stage: "error",
            message: `审校失败：${errMsg}`,
            status: "error",
          }));
          setNotice({ kind: "error", text: `审校失败：${errMsg}` });
        }
      } finally {
        if (streamAbortRef.current === controller) {
          streamAbortRef.current = null;
          setIsReviewing(false);
        }
      }
    },
    [
      session,
      runtimeStatus.offline_only,
      mode,
      selectedProfileId,
      selectedEndpointId,
      useDesensitize,
      summaryCheck,
    ]
  );

  const handleStopReview = useCallback(async () => {
    if (!session) return;
    try {
      await apiClient.cancelReview(session.id);
    } catch {
      // Ignore cancel API errors if stream already finished.
    }
    streamAbortRef.current?.abort();
  }, [session]);

  const handleRetryFailedChunks = useCallback(() => {
    if (!session || session.failed_chunks.length === 0) return;
    const indices = session.failed_chunks.map((c) => c.chunk_index);
    void runStreamReview(indices);
  }, [session, runStreamReview]);

  const fetchDesensitizePreview = useCallback(async () => {
    if (!session) return;
    const targetSessionId = session.id;
    setDesensitizeLoading(true);
    setDesensitizeError(null);
    try {
      const data = await apiClient.previewDesensitization(targetSessionId);
      if (activeSessionIdRef.current !== targetSessionId) return;
      setDesensitizePreview(data);
    } catch (err) {
      if (activeSessionIdRef.current !== targetSessionId) return;
      setDesensitizeError(formatError(err));
    } finally {
      if (activeSessionIdRef.current === targetSessionId) {
        setDesensitizeLoading(false);
      }
    }
  }, [session]);

  const handleOpenDesensitizePreview = useCallback(() => {
    setDesensitizeModalOpen(true);
    void fetchDesensitizePreview();
  }, [fetchDesensitizePreview]);

  const handleAcceptIssue = useCallback(
    async (
      issue: ReviewIssue,
      options?: { rememberRule?: boolean; targetTagId?: string | null }
    ): Promise<boolean> => {
      if (!session || isReviewing) return false;
      const targetSessionId = session.id;
      setBusyIssueId(issue.issue_id);
      setNotice(null);
      try {
        const resp = await apiClient.acceptIssue(targetSessionId, issue.issue_id, {
          remember_rule: Boolean(options?.rememberRule),
          target_tag_id: options?.targetTagId ?? defaultTargetTagId,
        });
        if (activeSessionIdRef.current !== targetSessionId) {
          return false;
        }
        setSession((prev) =>
          prev && prev.id === targetSessionId
            ? replaceBlockAndIssues(prev, resp.block, resp.block_issues, {
                edit_cursor: resp.edit_cursor,
                can_undo: resp.can_undo,
                can_redo: resp.can_redo,
              })
            : prev
        );
        return true;
      } catch (err) {
        if (activeSessionIdRef.current === targetSessionId) {
          setNotice({ kind: "error", text: `采纳修改失败：${formatError(err)}` });
        }
        return false;
      } finally {
        if (activeSessionIdRef.current === targetSessionId) {
          setBusyIssueId(null);
        }
      }
    },
    [session, isReviewing, defaultTargetTagId]
  );

  const handleIgnoreIssue = useCallback(
    async (issue: ReviewIssue): Promise<boolean> => {
      if (!session || isReviewing) return false;
      const targetSessionId = session.id;
      setBusyIssueId(issue.issue_id);
      setNotice(null);
      try {
        const resp = await apiClient.ignoreIssue(targetSessionId, issue.issue_id);
        if (activeSessionIdRef.current !== targetSessionId) {
          return false;
        }
        setSession((prev) =>
          prev && prev.id === targetSessionId
            ? {
                ...prev,
                issues: prev.issues.map((item) =>
                  item.issue_id === resp.issue.issue_id ? resp.issue : item
                ),
              }
            : prev
        );
        return true;
      } catch (err) {
        if (activeSessionIdRef.current === targetSessionId) {
          setNotice({ kind: "error", text: `忽略问题失败：${formatError(err)}` });
        }
        return false;
      } finally {
        if (activeSessionIdRef.current === targetSessionId) {
          setBusyIssueId(null);
        }
      }
    },
    [session, isReviewing]
  );

  const handleWhitelistIssue = useCallback(
    async (issue: ReviewIssue, targetTagId?: string | null): Promise<boolean> => {
      if (!session || isReviewing) return false;
      const targetSessionId = session.id;
      setBusyIssueId(issue.issue_id);
      setNotice(null);
      try {
        const resp = await apiClient.whitelistIssue(targetSessionId, issue.issue_id, {
          target_tag_id: targetTagId ?? defaultTargetTagId,
        });
        if (activeSessionIdRef.current !== targetSessionId) {
          return false;
        }
        const ignoredSet = new Set(resp.ignored_issue_ids);
        setSession((prev) =>
          prev && prev.id === targetSessionId
            ? {
                ...prev,
                issues: prev.issues.map((item) => {
                  if (item.issue_id === resp.issue.issue_id) {
                    return resp.issue;
                  }
                  if (ignoredSet.has(item.issue_id)) {
                    return { ...item, status: "ignored" };
                  }
                  return item;
                }),
              }
            : prev
        );
        setNotice({
          kind: "info",
          text: `已将“${issue.original_text}”加入白名单，并自动忽略全文 ${resp.ignored_issue_ids.length} 处同类提示。`,
        });
        return true;
      } catch (err) {
        if (activeSessionIdRef.current === targetSessionId) {
          setNotice({ kind: "error", text: `加入白名单失败：${formatError(err)}` });
        }
        return false;
      } finally {
        if (activeSessionIdRef.current === targetSessionId) {
          setBusyIssueId(null);
        }
      }
    },
    [session, isReviewing, defaultTargetTagId]
  );

  const handleBatchAccept = useCallback(async () => {
    if (!session || isReviewing) return;
    const targetSessionId = session.id;
    setIsBatchAccepting(true);
    setNotice(null);
    try {
      const resp = await apiClient.batchAccept(targetSessionId, { min_confidence: 0.85 });
      if (activeSessionIdRef.current !== targetSessionId) {
        return;
      }
      const refreshed = await apiClient.getSession(targetSessionId);
      if (activeSessionIdRef.current !== targetSessionId) {
        return;
      }
      setSession(refreshed);
      const skippedCount = resp.skipped_issue_ids?.length ?? 0;
      setNotice({
        kind: "info",
        text:
          skippedCount > 0
            ? `已批量采纳 ${resp.accepted_count} 条高置信度规则修改（已保留 ${skippedCount} 条需人工复核项）。`
            : `已批量采纳 ${resp.accepted_count} 条高置信度规则修改。`,
      });
    } catch (err) {
      if (activeSessionIdRef.current === targetSessionId) {
        setNotice({ kind: "error", text: `批量采纳失败：${formatError(err)}` });
      }
    } finally {
      if (activeSessionIdRef.current === targetSessionId) {
        setIsBatchAccepting(false);
      }
    }
  }, [session, isReviewing]);

  const handleEditBlock = useCallback(
    async (blockId: string, newText: string): Promise<string | null> => {
      if (!session) return "当前无活动会话";
      if (isReviewing) return "审校进行中，暂不可编辑段落";
      const targetSessionId = session.id;
      setSavingBlockId(blockId);
      try {
        const resp = await apiClient.editBlock(targetSessionId, blockId, newText);
        if (activeSessionIdRef.current !== targetSessionId) {
          return null;
        }
        if (resp.changed) {
          setSession((prev) =>
            prev && prev.id === targetSessionId
              ? replaceBlockAndIssues(prev, resp.block, resp.block_issues, {
                  edit_cursor: resp.edit_cursor,
                  can_undo: resp.can_undo,
                  can_redo: resp.can_redo,
                })
              : prev
          );
        }
        return null;
      } catch (err) {
        if (activeSessionIdRef.current !== targetSessionId) {
          return null;
        }
        return formatError(err);
      } finally {
        if (activeSessionIdRef.current === targetSessionId) {
          setSavingBlockId(null);
        }
      }
    },
    [session, isReviewing]
  );

  const handleRecheckBlock = useCallback(
    async (blockId: string) => {
      if (!session || isReviewing) return;
      const targetSessionId = session.id;
      setRecheckingBlockId(blockId);
      setNotice(null);
      try {
        const resp = await apiClient.recheckBlock(targetSessionId, blockId);
        if (activeSessionIdRef.current !== targetSessionId) {
          return;
        }
        setSession((prev) => {
          if (!prev || prev.id !== targetSessionId) return prev;
          const blk = prev.blocks.find((b) => b.block_id === blockId);
          if (!blk) return prev;
          return replaceBlockAndIssues(prev, blk, resp.block_issues, {
            edit_cursor: prev.edit_cursor,
            can_undo: prev.can_undo,
            can_redo: prev.can_redo,
          });
        });
      } catch (err) {
        if (activeSessionIdRef.current === targetSessionId) {
          setNotice({ kind: "error", text: `单段复检失败：${formatError(err)}` });
        }
      } finally {
        if (activeSessionIdRef.current === targetSessionId) {
          setRecheckingBlockId(null);
        }
      }
    },
    [session, isReviewing]
  );

  const handleUndo = useCallback(async () => {
    if (!session || isReviewing) return;
    const targetSessionId = session.id;
    setNotice(null);
    try {
      const resp = await apiClient.undoSession(targetSessionId);
      if (activeSessionIdRef.current !== targetSessionId) {
        return;
      }
      if (resp.applied && resp.block) {
        setSession((prev) =>
          prev && prev.id === targetSessionId
            ? replaceBlockAndIssues(prev, resp.block!, resp.block_issues, {
                edit_cursor: resp.edit_cursor,
                can_undo: resp.can_undo,
                can_redo: resp.can_redo,
              })
            : prev
        );
      }
    } catch (err) {
      if (activeSessionIdRef.current === targetSessionId) {
        setNotice({ kind: "error", text: `撤销失败：${formatError(err)}` });
      }
    }
  }, [session, isReviewing]);

  const handleRedo = useCallback(async () => {
    if (!session || isReviewing) return;
    const targetSessionId = session.id;
    setNotice(null);
    try {
      const resp = await apiClient.redoSession(targetSessionId);
      if (activeSessionIdRef.current !== targetSessionId) {
        return;
      }
      if (resp.applied && resp.block) {
        setSession((prev) =>
          prev && prev.id === targetSessionId
            ? replaceBlockAndIssues(prev, resp.block!, resp.block_issues, {
                edit_cursor: resp.edit_cursor,
                can_undo: resp.can_undo,
                can_redo: resp.can_redo,
              })
            : prev
        );
      }
    } catch (err) {
      if (activeSessionIdRef.current === targetSessionId) {
        setNotice({ kind: "error", text: `重做失败：${formatError(err)}` });
      }
    }
  }, [session, isReviewing]);

  const handleExport = useCallback(
    async (exportMode: ExportMode) => {
      if (!session) return;
      const targetSessionId = session.id;
      setIsExporting(true);
      setNotice(null);
      try {
        const { blob, filename } = await apiClient.exportSession(targetSessionId, exportMode);
        const url = URL.createObjectURL(blob);
        const a = document.createElement("a");
        a.href = url;
        a.download = filename;
        document.body.appendChild(a);
        a.click();
        a.remove();
        URL.revokeObjectURL(url);
      } catch (err) {
        if (activeSessionIdRef.current === targetSessionId) {
          setNotice({ kind: "error", text: `导出失败：${formatError(err)}` });
        }
      } finally {
        setIsExporting(false);
      }
    },
    [session]
  );

  return (
    <div className="flex h-full min-h-0 flex-col bg-[#f3f5f8]">
      <WorkbenchToolbar
        runtimeStatus={runtimeStatus}
        session={session}
        profiles={profiles}
        selectedProfileId={selectedProfileId}
        onProfileChange={setSelectedProfileId}
        mode={mode}
        onModeChange={setMode}
        endpoints={endpoints}
        selectedEndpointId={selectedEndpointId}
        onEndpointChange={setSelectedEndpointId}
        useDesensitize={useDesensitize}
        onUseDesensitizeChange={setUseDesensitize}
        summaryCheck={summaryCheck}
        onSummaryCheckChange={setSummaryCheck}
        isUploading={isUploading}
        isReviewing={isReviewing}
        reviewProgress={reviewProgress}
        onUploadFile={(file) => void handleUploadFile(file)}
        onOpenDesensitizePreview={handleOpenDesensitizePreview}
        onStartReview={() => void runStreamReview()}
        onStopReview={() => void handleStopReview()}
        onRetryFailedChunks={handleRetryFailedChunks}
        onUndo={() => void handleUndo()}
        onRedo={() => void handleRedo()}
        onExport={(m) => void handleExport(m)}
        isExporting={isExporting}
      />

      {/* Global inline notice */}
      {notice && (
        <div
          role={notice.kind === "error" ? "alert" : "status"}
          className={`flex items-center justify-between gap-3 border-b px-4 py-2 text-xs ${
            notice.kind === "error"
              ? "border-rose-200 bg-rose-50 text-rose-800"
              : "border-emerald-200 bg-emerald-50 text-emerald-800"
          }`}
        >
          <div className="flex items-center gap-2">
            <AlertCircle className="h-4 w-4 shrink-0" />
            <span>{notice.text}</span>
          </div>
          <button
            type="button"
            aria-label="关闭通知"
            onClick={() => setNotice(null)}
            className="rounded p-0.5 opacity-75 hover:opacity-100"
          >
            <X className="h-3.5 w-3.5" />
          </button>
        </div>
      )}

      {/* Main split workbench area */}
      {loadingSession && !session ? (
        <div className="flex flex-1 items-center justify-center gap-2 text-sm text-slate-500">
          <Loader2 className="h-5 w-5 animate-spin text-blue-600" />
          正在加载审校会话...
        </div>
      ) : !session ? (
        <div className="flex flex-1 items-center justify-center p-6">
          <div
            onDragOver={(e) => e.preventDefault()}
            onDrop={(e) => {
              e.preventDefault();
              const file = e.dataTransfer.files?.[0];
              if (file) {
                void handleUploadFile(file);
              }
            }}
            className="w-full max-w-xl rounded-2xl border-2 border-dashed border-slate-300 bg-white px-8 py-12 text-center shadow-xs"
          >
            <div className="mx-auto mb-4 flex h-12 w-12 items-center justify-center rounded-xl bg-blue-50 text-blue-600">
              <FileUp className="h-6 w-6" />
            </div>
            <h2 className="text-lg font-semibold text-slate-900">上传技术报告开始审校</h2>
            <p className="mt-2 text-sm text-slate-500">
              支持 <span className="font-mono text-slate-700">.docx</span>（保留格式与批注回写）、
              <span className="font-mono text-slate-700">.md</span>、
              <span className="font-mono text-slate-700">.txt</span> 及文本层{" "}
              <span className="font-mono text-slate-700">.pdf</span>（只读审校），拖放文件到此处或点击下方按钮选择。
            </p>

            <input
              ref={emptyFileInputRef}
              type="file"
              accept=".docx,.md,.txt,.pdf"
              className="hidden"
              onChange={(e) => {
                const file = e.target.files?.[0];
                if (file) {
                  void handleUploadFile(file);
                  e.target.value = "";
                }
              }}
            />

            <button
              type="button"
              onClick={() => emptyFileInputRef.current?.click()}
              disabled={isUploading}
              className="mt-6 inline-flex items-center gap-2 rounded-lg bg-blue-600 px-5 py-2.5 text-sm font-medium text-white shadow-xs hover:bg-blue-700 disabled:opacity-50"
            >
              {isUploading ? (
                <Loader2 className="h-4 w-4 animate-spin" />
              ) : (
                <FileUp className="h-4 w-4" />
              )}
              {isUploading ? "正在解析文档..." : "选择报告文件"}
            </button>

            <div className="mt-6 flex flex-wrap items-center justify-center gap-3 text-xs text-slate-500">
              {runtimeStatus.offline_only ? (
                <span className="inline-flex items-center gap-1 rounded-full bg-emerald-50 px-3 py-1 font-medium text-emerald-700">
                  <Lock className="h-3.5 w-3.5" />
                  当前已启用服务级纯离线硬锁（零外部请求）
                </span>
              ) : (
                <span className="inline-flex items-center gap-1 rounded-full bg-slate-100 px-3 py-1 text-slate-600">
                  <ShieldCheck className="h-3.5 w-3.5 text-indigo-600" />
                  支持纯离线毫秒校对与本地可逆脱敏大模型辅助
                </span>
              )}
            </div>
          </div>
        </div>
      ) : (
        <div className="flex min-h-0 flex-1 flex-col lg:flex-row">
          {/* Left document reading pane (~62% width on desktop) */}
          <div className="flex min-h-0 w-full flex-col lg:w-[62%]">
            <DocumentPane
              session={session}
              runtimeStatus={runtimeStatus}
              viewMode={viewMode}
              onViewModeChange={setViewMode}
              selectedIssueId={selectedIssueId}
              pulsingBlockId={pulsingBlockId}
              blockRefs={blockRefs}
              isReviewing={isReviewing}
              busyIssueId={busyIssueId}
              recheckingBlockId={recheckingBlockId}
              savingBlockId={savingBlockId}
              onSelectIssue={handleSelectIssue}
              onAcceptIssue={(iss) =>
                handleAcceptIssue(iss, {
                  rememberRule: false,
                  targetTagId: defaultTargetTagId,
                })
              }
              onIgnoreIssue={(iss) => handleIgnoreIssue(iss)}
              onWhitelistIssue={(iss) => handleWhitelistIssue(iss, defaultTargetTagId)}
              onEditBlock={handleEditBlock}
              onRecheckBlock={handleRecheckBlock}
            />
          </div>

          {/* Right issue inspector pane (~38% width on desktop) */}
          <div className="flex min-h-0 w-full flex-col lg:w-[38%]">
            <IssueListPane
              issues={session.issues}
              blocksById={blocksById}
              tags={tags}
              defaultTargetTagId={defaultTargetTagId}
              selectedIssueId={selectedIssueId}
              isReviewing={isReviewing}
              busyIssueId={busyIssueId}
              isBatchAccepting={isBatchAccepting}
              onSelectIssue={handleSelectIssue}
              onAcceptIssue={(iss, opts) => void handleAcceptIssue(iss, opts)}
              onIgnoreIssue={(iss) => void handleIgnoreIssue(iss)}
              onWhitelistIssue={(iss, tagId) => void handleWhitelistIssue(iss, tagId)}
              onBatchAccept={() => void handleBatchAccept()}
            />
          </div>
        </div>
      )}

      <DesensitizePreviewModal
        isOpen={desensitizeModalOpen}
        loading={desensitizeLoading}
        error={desensitizeError}
        preview={desensitizePreview}
        onClose={() => setDesensitizeModalOpen(false)}
        onRefresh={() => void fetchDesensitizePreview()}
      />
    </div>
  );
}
