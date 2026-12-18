export type FileFormat = "docx" | "md" | "txt" | "pdf";
export type DocumentViewMode = "original" | "simplified" | "pdf";
export type BlockType = "heading" | "paragraph" | "table_cell" | "pdf_page_block";
export type BlockAlignment = "left" | "center" | "right" | "both";
export type IssueSeverity = "error" | "warning" | "info";
export type IssueSource = "lexicon" | "hard_rule" | "llm" | "hybrid";
export type IssueStatus = "pending" | "accepted" | "ignored" | "superseded";
export type ReviewMode = "offline" | "hybrid";
export type SessionStatus =
  | "uploaded"
  | "reviewing"
  | "reviewed"
  | "partial_failed"
  | "cancelled"
  | "failed";

export type ExportMode =
  | "modified_docx"
  | "commented_edited_docx"
  | "commented_original_docx"
  | "modified_text"
  | "summary_xlsx"
  | "summary_md";

// ---------------------------------------------------------------------------
// System
// ---------------------------------------------------------------------------

export interface RuntimeStatus {
  status: string;
  version: string;
  offline_only: boolean;
  lan_llm_only: boolean;
  max_upload_bytes: number;
  libreoffice_available?: boolean;
  libreoffice_version?: string | null;
  csc_enabled?: boolean;
  csc_model_ready?: boolean;
  csc_model_dir?: string | null;
}

// ---------------------------------------------------------------------------
// Documents, Sessions & Review
// ---------------------------------------------------------------------------

export interface ProtectedSpan {
  start: number;
  end: number;
  kind: string;
}

export interface BlockImageMeta {
  media_name: string;
  rel_id?: string;
  content_type?: string;
  renderable: boolean;
  width_pt?: number | null;
  height_pt?: number | null;
  source_kind?: string;
}

export interface DocumentBlock {
  block_id: string;
  block_type: BlockType;
  order_index: number;
  heading_level: number | null;
  auto_number_prefix: string | null;
  original_text: string;
  text: string;
  editable: boolean;
  protected_spans: ProtectedSpan[];
  source_meta: Record<string, unknown>;
  page_number: number | null;
}

export interface TableCellInfo {
  row_idx: number;
  col_idx: number;
  row_span: number;
  col_span: number;
  block_ids: string[];
}

export interface TableContainer {
  table_idx: number;
  rows: number;
  cols: number;
  cells: TableCellInfo[];
}

export interface DraftIssue {
  block_id: string;
  start_offset: number;
  end_offset: number;
  original_text: string;
  suggested_text: string;
  category: string;
  severity: IssueSeverity;
  source: IssueSource;
  reason: string;
  is_paragraph_level: boolean;
  confidence: number;
  rule_code: string;
}

export interface ReviewIssue extends DraftIssue {
  issue_id: string;
  session_id: string;
  orig_start_offset: number | null;
  orig_end_offset: number | null;
  status: IssueStatus;
}

export interface EditOperation {
  op_id: string;
  session_id: string;
  block_id: string;
  before_text: string;
  after_text: string;
  edit_start: number;
  edit_end: number;
  new_text: string;
  before_protected_spans: ProtectedSpan[];
  after_protected_spans: ProtectedSpan[];
  issue_snapshots_before: Record<string, unknown>[];
  issue_snapshots_after: Record<string, unknown>[];
  trigger_issue_id: string | null;
  created_at: string;
}

export interface FailedChunk {
  chunk_index: number;
  block_ids: string[];
  error: string;
}

export interface SessionUploadResponse {
  id: string;
  title: string;
  filename: string;
  file_format: FileFormat;
  profile_id: string;
  mode: ReviewMode;
  status: SessionStatus;
  has_tracked_changes: boolean;
  warnings: string[];
  block_count: number;
  char_count: number;
  created_at: string;
  updated_at: string;
}

export interface SessionSummary {
  id: string;
  title: string;
  filename: string;
  file_format: FileFormat;
  profile_id: string;
  mode: ReviewMode;
  status: SessionStatus;
  has_tracked_changes: boolean;
  warnings: string[];
  block_count: number;
  issue_count: number;
  pending_issue_count: number;
  created_at: string;
  updated_at: string;
}

export interface SessionDetail {
  id: string;
  title: string;
  filename: string;
  file_format: FileFormat;
  profile_id: string;
  mode: ReviewMode;
  status: SessionStatus;
  has_tracked_changes: boolean;
  warnings: string[];
  tables: TableContainer[];
  blocks: DocumentBlock[];
  issues: ReviewIssue[];
  can_undo: boolean;
  can_redo: boolean;
  edit_cursor: number;
  failed_chunks: FailedChunk[];
  created_at: string;
  updated_at: string;
}

export interface ReviewStreamRequest {
  profile_id?: string;
  mode?: ReviewMode;
  endpoint_id?: string | null;
  use_desensitize?: boolean;
  summary_check?: boolean;
  retry_chunk_indices?: number[] | null;
}

export interface ReviewSseProgressEvent {
  type: "progress";
  stage: string;
  percent: number;
  completed?: number;
  total?: number;
  message?: string;
}

export interface ReviewSseIssuesEvent {
  type: "issues";
  stage: string;
  issues?: DraftIssue[];
  issue_count?: number;
  chunk_index?: number;
  block_ids?: string[];
}

export interface ReviewSseChunkErrorEvent {
  type: "chunk_error";
  stage: string;
  chunk_index: number;
  block_ids: string[];
  error: string;
}

export interface ReviewSseCancelledEvent {
  type: "cancelled";
  stage: string;
  percent: number;
  completed?: number;
  total?: number;
}

export interface ReviewSseDoneEvent {
  type: "done";
  session_id: string;
  status: SessionStatus;
  cancelled: boolean;
  total_issues: number;
  new_issues?: number;
  retried_chunks?: number[];
  failed_chunks: FailedChunk[];
}

export interface ReviewSseErrorEvent {
  type: "error";
  detail: string;
}

export type ReviewSseEvent =
  | ReviewSseProgressEvent
  | ReviewSseIssuesEvent
  | ReviewSseChunkErrorEvent
  | ReviewSseCancelledEvent
  | ReviewSseDoneEvent
  | ReviewSseErrorEvent;

export interface ReviewStartResponse {
  job_id: string;
  session_id: string;
  status: SessionStatus;
  stage: string;
  percent: number;
  message: string;
  next_cursor: number;
  done: boolean;
  events: ReviewSseEvent[];
}

export interface ReviewStatusResponse {
  job_id: string;
  session_id: string;
  status: SessionStatus;
  stage: string;
  percent: number;
  completed: number;
  total: number;
  message: string;
  streamed_issue_count: number;
  total_issues: number;
  failed_chunks: FailedChunk[];
  cancelled: boolean;
  error_detail: string | null;
  done: boolean;
  next_cursor: number;
  events: ReviewSseEvent[];
}

export interface ReviewStreamHandlers {
  onProgress?: (event: ReviewSseProgressEvent) => void;
  onIssues?: (event: ReviewSseIssuesEvent) => void;
  onChunkError?: (event: ReviewSseChunkErrorEvent) => void;
  onCancelled?: (event: ReviewSseCancelledEvent) => void;
  onDone?: (event: ReviewSseDoneEvent) => void;
  onError?: (event: ReviewSseErrorEvent) => void;
}

export interface CancelReviewResponse {
  session_id: string;
  cancelled: boolean;
}

export interface DesensitizePreviewItem {
  block_id: string;
  original_text: string;
  masked_text: string;
  changed: boolean;
}

export interface DesensitizeMapping {
  placeholder: string;
  original: string;
  category: string;
}

export interface DesensitizePreviewResponse {
  session_id: string;
  items: DesensitizePreviewItem[];
  mappings: DesensitizeMapping[];
  total_hits: number;
}

export interface AcceptIssueRequest {
  remember_rule?: boolean;
  target_tag_id?: string | null;
}

export interface AcceptIssueResponse {
  session_id: string;
  issue: ReviewIssue;
  block: DocumentBlock;
  block_issues: ReviewIssue[];
  edit_op: EditOperation;
  edit_cursor: number;
  can_undo: boolean;
  can_redo: boolean;
  feedback: Record<string, unknown> | null;
}

export interface IgnoreIssueResponse {
  session_id: string;
  issue: ReviewIssue;
  feedback: Record<string, unknown> | null;
}

export interface WhitelistIssueRequest {
  target_tag_id?: string | null;
}

export interface WhitelistIssueResponse {
  session_id: string;
  issue: ReviewIssue;
  ignored_issue_ids: string[];
  feedback: Record<string, unknown> | null;
}

export interface BatchAcceptRequest {
  min_confidence?: number;
}

export interface BatchAcceptResponse {
  session_id: string;
  accepted_count: number;
  accepted_issue_ids: string[];
  skipped_issue_ids: string[];
  edit_cursor: number;
  can_undo: boolean;
  can_redo: boolean;
}

export interface EditBlockResponse {
  session_id: string;
  block: DocumentBlock;
  block_issues: ReviewIssue[];
  changed: boolean;
  edit_ops: EditOperation[];
  edit_cursor: number;
  can_undo: boolean;
  can_redo: boolean;
}

export interface RecheckBlockResponse {
  session_id: string;
  block_id: string;
  block_issues: ReviewIssue[];
}

export interface UndoRedoResponse {
  session_id: string;
  applied: boolean;
  op_id: string | null;
  block: DocumentBlock | null;
  block_issues: ReviewIssue[];
  edit_cursor: number;
  can_undo: boolean;
  can_redo: boolean;
}

// ---------------------------------------------------------------------------
// Corpus & Lexicon (Consumed by Workbench & Task 11 CorpusLexiconPage)
// ---------------------------------------------------------------------------

export interface LexiconTag {
  id: string;
  name: string;
  description: string;
  is_builtin_global: boolean;
  created_at: string;
}

export interface CreateTagRequest {
  name: string;
  description?: string;
}

export interface MinedTermPreview {
  term: string;
  pinyin_full: string;
  pinyin_initials: string;
  frequency: number;
}

export interface IngestDocumentResult {
  duplicate: boolean;
  document_id: string;
  filename: string;
  tag_id: string;
  char_count: number;
  term_extracted_count: number;
  mined_terms: MinedTermPreview[];
}

export interface CorpusIngestResponse {
  tag_id: string;
  ingested_count: number;
  duplicate_count: number;
  results: IngestDocumentResult[];
  mined_terms: MinedTermPreview[];
}

export interface CorpusDocument {
  id: string;
  filename: string;
  file_hash_sha256: string;
  tag_id: string;
  char_count: number;
  term_extracted_count: number;
  created_at: string;
}

export type TermType = "auto_mined" | "manual_standard" | "whitelist";

export interface LexiconTerm {
  id: string;
  term: string;
  pinyin_full: string;
  pinyin_initials: string;
  term_type: TermType;
  frequency: number;
  doc_frequency: number;
  tag_id: string;
  note: string;
  is_active: boolean;
  updated_at: string;
}

export interface UpsertTermRequest {
  term: string;
  term_type?: TermType;
  frequency?: number;
  doc_frequency?: number;
  tag_id?: string;
  note?: string;
  is_active?: boolean;
  pinyin_full?: string | null;
  pinyin_initials?: string | null;
}

export type ConfusionRuleKind = "typo" | "confused_concept" | "deprecated_term";

export interface ConfusionRule {
  id: string;
  wrong_text: string;
  canonical_text: string;
  rule_kind: ConfusionRuleKind;
  context_keywords: string[];
  explanation: string;
  severity: IssueSeverity;
  tag_id: string;
  source: "manual" | "feedback";
  is_active: boolean;
  updated_at: string;
}

export interface UpsertConfusionRequest {
  wrong_text: string;
  canonical_text?: string;
  rule_kind?: ConfusionRuleKind;
  context_keywords?: string[];
  explanation?: string;
  severity?: IssueSeverity;
  tag_id?: string;
  source?: "manual" | "feedback";
  is_active?: boolean;
  rule_id?: string | null;
}

export interface TermCollocation {
  id: string;
  left_term: string;
  right_term: string;
  frequency: number;
  tag_id: string;
  updated_at: string;
}

export type CorpusKind = "terms" | "confusions";
export type CorpusDataFormat = "csv" | "json";

export interface CorpusImportRequest {
  kind?: CorpusKind;
  format?: CorpusDataFormat;
  tag_id?: string;
  content: string;
}

export interface CorpusImportResponse {
  kind: CorpusKind;
  format: CorpusDataFormat;
  tag_id: string;
  imported_count: number;
}

// ---------------------------------------------------------------------------
// Profiles & Desensitization (Consumed by Workbench & Task 11 ProfilesDesensitizePage)
// ---------------------------------------------------------------------------

export interface ReviewProfile {
  id: string;
  name: string;
  description: string;
  enabled_rules: Record<string, boolean>;
  llm_system_prompt: string;
  llm_checklist: string[];
  is_default: boolean;
  tag_ids: string[];
  primary_tag_id: string | null;
  created_at: string;
  updated_at: string;
}

export interface CreateProfileRequest {
  name: string;
  description?: string;
  enabled_rules?: Record<string, boolean>;
  llm_system_prompt?: string;
  llm_checklist?: string[];
  tag_ids?: string[];
  primary_tag_id?: string | null;
}

export interface UpdateProfileRequest {
  name?: string;
  description?: string;
  enabled_rules?: Record<string, boolean>;
  llm_system_prompt?: string;
  llm_checklist?: string[];
  tag_ids?: string[];
  primary_tag_id?: string | null;
}

export type DesensitizeMatchType = "exact" | "regex";

export interface DesensitizeRule {
  id: string;
  name: string;
  match_type: DesensitizeMatchType;
  pattern: string;
  category: string;
  is_active: boolean;
  created_at: string;
  updated_at: string;
}

export interface CreateDesensitizeRuleRequest {
  name: string;
  match_type?: DesensitizeMatchType;
  pattern: string;
  category?: string;
  is_active?: boolean;
}

export interface UpdateDesensitizeRuleRequest {
  name?: string;
  match_type?: DesensitizeMatchType;
  pattern?: string;
  category?: string;
  is_active?: boolean;
}

export interface TestDesensitizeRuleDraft {
  name: string;
  match_type: DesensitizeMatchType;
  pattern: string;
  category?: string;
  is_active?: boolean;
}

export interface TestDesensitizeRequest {
  text: string;
  rules?: TestDesensitizeRuleDraft[] | null;
}

export interface TestDesensitizeResponse {
  masked_text: string;
  restored_text: string;
  mappings: DesensitizeMapping[];
  total_hits: number;
}

// ---------------------------------------------------------------------------
// Settings / LLM Endpoints (Consumed by Workbench & Task 11 SettingsHistoryPage)
// ---------------------------------------------------------------------------

export interface LlmEndpoint {
  id: string;
  name: string;
  base_url: string;
  api_key_masked: string;
  model: string;
  temperature: number;
  max_chunk_chars: number;
  concurrency: number;
  timeout_sec: number;
  is_default: boolean;
  created_at: string;
  updated_at: string;
}

export interface CreateEndpointRequest {
  name: string;
  base_url: string;
  api_key?: string;
  model: string;
  temperature?: number;
  max_chunk_chars?: number;
  concurrency?: number;
  timeout_sec?: number;
  is_default?: boolean;
}

export interface UpdateEndpointRequest {
  name?: string;
  base_url?: string;
  api_key?: string;
  clear_api_key?: boolean;
  model?: string;
  temperature?: number;
  max_chunk_chars?: number;
  concurrency?: number;
  timeout_sec?: number;
  is_default?: boolean;
}

export interface EndpointTestResponse {
  ok: boolean;
  model: string;
  base_url: string;
  latency_ms: number;
  reply_preview: string;
  error: string | null;
}
