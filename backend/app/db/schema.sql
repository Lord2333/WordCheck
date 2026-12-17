PRAGMA foreign_keys = ON;
PRAGMA journal_mode = WAL;

CREATE TABLE IF NOT EXISTS lexicon_tags (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL UNIQUE,
    description TEXT NOT NULL DEFAULT '',
    is_builtin_global INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now'))
);

CREATE TABLE IF NOT EXISTS review_profiles (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL UNIQUE,
    description TEXT NOT NULL DEFAULT '',
    enabled_rules_json TEXT NOT NULL DEFAULT '{}',
    llm_system_prompt TEXT NOT NULL DEFAULT '',
    llm_checklist_json TEXT NOT NULL DEFAULT '[]',
    is_default INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now')),
    updated_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now'))
);

CREATE TABLE IF NOT EXISTS profile_lexicon_tags (
    profile_id TEXT NOT NULL REFERENCES review_profiles(id) ON DELETE CASCADE,
    tag_id TEXT NOT NULL REFERENCES lexicon_tags(id) ON DELETE CASCADE,
    is_primary_write_target INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (profile_id, tag_id)
);

CREATE INDEX IF NOT EXISTS idx_profile_lexicon_tags_tag_id
    ON profile_lexicon_tags(tag_id);

CREATE TABLE IF NOT EXISTS corpus_documents (
    id TEXT PRIMARY KEY,
    filename TEXT NOT NULL,
    file_hash_sha256 TEXT NOT NULL,
    tag_id TEXT NOT NULL DEFAULT 'global' REFERENCES lexicon_tags(id) ON DELETE CASCADE,
    char_count INTEGER NOT NULL DEFAULT 0,
    term_extracted_count INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now')),
    UNIQUE (file_hash_sha256, tag_id)
);

CREATE INDEX IF NOT EXISTS idx_corpus_documents_tag_id
    ON corpus_documents(tag_id);

CREATE TABLE IF NOT EXISTS lexicon_terms (
    id TEXT PRIMARY KEY,
    term TEXT NOT NULL,
    pinyin_full TEXT NOT NULL DEFAULT '',
    pinyin_initials TEXT NOT NULL DEFAULT '',
    term_type TEXT NOT NULL DEFAULT 'auto_mined'
        CHECK (term_type IN ('auto_mined', 'manual_standard', 'whitelist')),
    frequency INTEGER NOT NULL DEFAULT 1,
    doc_frequency INTEGER NOT NULL DEFAULT 1,
    tag_id TEXT NOT NULL DEFAULT 'global' REFERENCES lexicon_tags(id) ON DELETE CASCADE,
    note TEXT NOT NULL DEFAULT '',
    is_active INTEGER NOT NULL DEFAULT 1,
    updated_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now')),
    UNIQUE (tag_id, term)
);

CREATE INDEX IF NOT EXISTS idx_lexicon_terms_tag_type
    ON lexicon_terms(tag_id, term_type, is_active);

CREATE INDEX IF NOT EXISTS idx_lexicon_terms_pinyin
    ON lexicon_terms(pinyin_full);

CREATE TABLE IF NOT EXISTS term_collocations (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    left_term TEXT NOT NULL,
    right_term TEXT NOT NULL,
    frequency INTEGER NOT NULL DEFAULT 1,
    tag_id TEXT NOT NULL DEFAULT 'global' REFERENCES lexicon_tags(id) ON DELETE CASCADE,
    updated_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now')),
    UNIQUE (tag_id, left_term, right_term)
);

CREATE INDEX IF NOT EXISTS idx_term_collocations_tag_freq
    ON term_collocations(tag_id, frequency DESC);

CREATE TABLE IF NOT EXISTS confusion_rules (
    id TEXT PRIMARY KEY,
    wrong_text TEXT NOT NULL,
    canonical_text TEXT NOT NULL,
    rule_kind TEXT NOT NULL DEFAULT 'typo'
        CHECK (rule_kind IN ('typo', 'confused_concept', 'deprecated_term')),
    context_keywords_json TEXT NOT NULL DEFAULT '[]',
    explanation TEXT NOT NULL DEFAULT '',
    severity TEXT NOT NULL DEFAULT 'error'
        CHECK (severity IN ('error', 'warning', 'info')),
    tag_id TEXT NOT NULL DEFAULT 'global' REFERENCES lexicon_tags(id) ON DELETE CASCADE,
    source TEXT NOT NULL DEFAULT 'manual'
        CHECK (source IN ('manual', 'feedback')),
    is_active INTEGER NOT NULL DEFAULT 1,
    updated_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now')),
    UNIQUE (tag_id, wrong_text, canonical_text)
);

CREATE INDEX IF NOT EXISTS idx_confusion_rules_tag_active
    ON confusion_rules(tag_id, is_active);

CREATE TABLE IF NOT EXISTS desensitize_rules (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    match_type TEXT NOT NULL CHECK (match_type IN ('exact', 'regex')),
    pattern TEXT NOT NULL,
    category TEXT NOT NULL DEFAULT 'SENSITIVE',
    is_active INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now')),
    updated_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now'))
);

CREATE TABLE IF NOT EXISTS llm_endpoints (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    base_url TEXT NOT NULL,
    api_key_encrypted TEXT NOT NULL DEFAULT '',
    model TEXT NOT NULL,
    temperature REAL NOT NULL DEFAULT 0.1,
    max_chunk_chars INTEGER NOT NULL DEFAULT 3000,
    concurrency INTEGER NOT NULL DEFAULT 2,
    timeout_sec INTEGER NOT NULL DEFAULT 60,
    is_default INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now')),
    updated_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now'))
);

CREATE TABLE IF NOT EXISTS review_sessions (
    id TEXT PRIMARY KEY,
    title TEXT NOT NULL,
    filename TEXT NOT NULL,
    file_format TEXT NOT NULL CHECK (file_format IN ('docx', 'md', 'txt', 'pdf')),
    source_path TEXT NOT NULL,
    profile_id TEXT DEFAULT 'default' REFERENCES review_profiles(id) ON DELETE SET NULL,
    mode TEXT NOT NULL DEFAULT 'offline' CHECK (mode IN ('offline', 'hybrid')),
    status TEXT NOT NULL DEFAULT 'uploaded',
    has_tracked_changes INTEGER NOT NULL DEFAULT 0,
    warnings_json TEXT NOT NULL DEFAULT '[]',
    tables_json TEXT NOT NULL DEFAULT '[]',
    edit_cursor INTEGER NOT NULL DEFAULT 0,
    failed_chunks_json TEXT NOT NULL DEFAULT '[]',
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now')),
    updated_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now'))
);

CREATE INDEX IF NOT EXISTS idx_review_sessions_updated
    ON review_sessions(updated_at DESC);

CREATE TABLE IF NOT EXISTS review_blocks (
    session_id TEXT NOT NULL REFERENCES review_sessions(id) ON DELETE CASCADE,
    block_id TEXT NOT NULL,
    block_type TEXT NOT NULL
        CHECK (block_type IN ('heading', 'paragraph', 'table_cell', 'pdf_page_block')),
    order_index INTEGER NOT NULL,
    heading_level INTEGER,
    auto_number_prefix TEXT,
    original_text TEXT NOT NULL,
    text TEXT NOT NULL,
    editable INTEGER NOT NULL DEFAULT 1,
    protected_spans_json TEXT NOT NULL DEFAULT '[]',
    source_meta_json TEXT NOT NULL DEFAULT '{}',
    page_number INTEGER,
    PRIMARY KEY (session_id, block_id),
    UNIQUE (session_id, order_index)
);

CREATE INDEX IF NOT EXISTS idx_review_blocks_session_order
    ON review_blocks(session_id, order_index);

CREATE TABLE IF NOT EXISTS review_issues (
    issue_id TEXT PRIMARY KEY,
    session_id TEXT NOT NULL REFERENCES review_sessions(id) ON DELETE CASCADE,
    block_id TEXT NOT NULL,
    start_offset INTEGER NOT NULL,
    end_offset INTEGER NOT NULL,
    orig_start_offset INTEGER,
    orig_end_offset INTEGER,
    original_text TEXT NOT NULL,
    suggested_text TEXT NOT NULL DEFAULT '',
    category TEXT NOT NULL DEFAULT 'general',
    severity TEXT NOT NULL DEFAULT 'warning'
        CHECK (severity IN ('error', 'warning', 'info')),
    source TEXT NOT NULL
        CHECK (source IN ('lexicon', 'hard_rule', 'llm', 'hybrid')),
    reason TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'pending'
        CHECK (status IN ('pending', 'accepted', 'ignored', 'superseded')),
    is_paragraph_level INTEGER NOT NULL DEFAULT 0,
    confidence REAL NOT NULL DEFAULT 0.8,
    rule_code TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now')),
    updated_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now')),
    FOREIGN KEY (session_id, block_id)
        REFERENCES review_blocks(session_id, block_id) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_review_issues_session_block
    ON review_issues(session_id, block_id);

CREATE INDEX IF NOT EXISTS idx_review_issues_session_status
    ON review_issues(session_id, status);

CREATE TABLE IF NOT EXISTS review_edits (
    op_id TEXT PRIMARY KEY,
    session_id TEXT NOT NULL REFERENCES review_sessions(id) ON DELETE CASCADE,
    seq_no INTEGER NOT NULL,
    block_id TEXT NOT NULL,
    before_text TEXT NOT NULL,
    after_text TEXT NOT NULL,
    edit_start INTEGER NOT NULL,
    edit_end INTEGER NOT NULL,
    new_text TEXT NOT NULL,
    before_protected_spans_json TEXT NOT NULL DEFAULT '[]',
    after_protected_spans_json TEXT NOT NULL DEFAULT '[]',
    issue_snapshots_before_json TEXT NOT NULL DEFAULT '[]',
    issue_snapshots_after_json TEXT NOT NULL DEFAULT '[]',
    trigger_issue_id TEXT,
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now')),
    UNIQUE (session_id, seq_no),
    FOREIGN KEY (session_id, block_id)
        REFERENCES review_blocks(session_id, block_id) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_review_edits_session_seq
    ON review_edits(session_id, seq_no);

CREATE TABLE IF NOT EXISTS feedback_events (
    id TEXT PRIMARY KEY,
    session_id TEXT NOT NULL,
    issue_id TEXT NOT NULL,
    action TEXT NOT NULL
        CHECK (action IN ('accepted', 'ignored', 'whitelisted', 'custom_fix')),
    wrong_text TEXT NOT NULL,
    canonical_text TEXT,
    tag_id TEXT NOT NULL DEFAULT 'global' REFERENCES lexicon_tags(id) ON DELETE SET DEFAULT,
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now'))
);

CREATE INDEX IF NOT EXISTS idx_feedback_events_tag_action
    ON feedback_events(tag_id, action);

CREATE INDEX IF NOT EXISTS idx_feedback_events_pair
    ON feedback_events(tag_id, wrong_text, canonical_text);
