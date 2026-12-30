-- Claw View central PostgreSQL schema (v1).
-- Guest runs are physically isolated in local ephemeral SQLite and never touch this schema.

CREATE TABLE users (
    username TEXT PRIMARY KEY,
    display_name TEXT,
    email TEXT,
    groups JSONB NOT NULL DEFAULT '[]'::jsonb,
    is_admin BOOLEAN NOT NULL DEFAULT FALSE,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    last_seen_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE TABLE auth_sessions (
    token_hash CHAR(64) PRIMARY KEY,
    context_id TEXT NOT NULL,
    username TEXT NOT NULL REFERENCES users(username) ON DELETE CASCADE,
    display_name TEXT,
    email TEXT,
    groups JSONB NOT NULL DEFAULT '[]'::jsonb,
    is_admin BOOLEAN NOT NULL DEFAULT FALSE,
    theme TEXT,
    auth_source TEXT NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    expires_at TIMESTAMPTZ NOT NULL,
    revoked_at TIMESTAMPTZ
);

CREATE INDEX idx_auth_sessions_expires ON auth_sessions(expires_at);
CREATE INDEX idx_auth_sessions_username ON auth_sessions(username);

CREATE TABLE documents (
    id TEXT PRIMARY KEY,
    sha256 CHAR(64) NOT NULL UNIQUE,
    file_size BIGINT NOT NULL,
    storage_path TEXT NOT NULL,
    original_filename TEXT NOT NULL,
    current_run_id TEXT,
    data_version BIGINT NOT NULL DEFAULT 1,
    verification_status TEXT NOT NULL DEFAULT 'unverified',
    verified_by TEXT,
    verified_at TIMESTAMPTZ,
    verified_data_version BIGINT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX idx_documents_current_run ON documents(current_run_id);

CREATE TABLE user_documents (
    id TEXT PRIMARY KEY,
    username TEXT NOT NULL REFERENCES users(username) ON DELETE CASCADE,
    document_id TEXT NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
    uploaded_filename TEXT NOT NULL,
    upload_count INTEGER NOT NULL DEFAULT 1,
    first_uploaded_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    last_uploaded_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    hidden_at TIMESTAMPTZ,
    UNIQUE (username, document_id)
);

CREATE INDEX idx_user_documents_user_recent
    ON user_documents(username, last_uploaded_at DESC, id DESC)
    WHERE hidden_at IS NULL;
CREATE INDEX idx_user_documents_document
    ON user_documents(document_id)
    WHERE hidden_at IS NULL;
CREATE INDEX idx_user_documents_all_recent
    ON user_documents(last_uploaded_at DESC, id DESC)
    WHERE hidden_at IS NULL;

CREATE TABLE runs (
    id TEXT PRIMARY KEY,
    document_id TEXT REFERENCES documents(id) ON DELETE SET NULL,
    pdf_name TEXT NOT NULL,
    pdf_path TEXT NOT NULL,
    run_dir TEXT NOT NULL,
    status TEXT NOT NULL,
    total_pages INTEGER NOT NULL DEFAULT 0,
    current_page INTEGER NOT NULL DEFAULT 0,
    current_module INTEGER NOT NULL DEFAULT 0,
    error TEXT,
    delete_when_done INTEGER NOT NULL DEFAULT 0,
    project TEXT,
    revision TEXT,
    author TEXT,
    drawing_date TEXT,
    project_user_set INTEGER NOT NULL DEFAULT 0,
    revision_user_set INTEGER NOT NULL DEFAULT 0,
    author_user_set INTEGER NOT NULL DEFAULT 0,
    drawing_date_user_set INTEGER NOT NULL DEFAULT 0,
    backend_instance_id TEXT,
    pdf_sha256 TEXT,
    resume_requested INTEGER NOT NULL DEFAULT 0,
    estimated_points INTEGER,
    estimated_pages INTEGER,
    prescan_status TEXT NOT NULL DEFAULT 'pending',
    attempt_id INTEGER NOT NULL DEFAULT 0,
    plan_ready INTEGER NOT NULL DEFAULT 0,
    data_version BIGINT NOT NULL DEFAULT 1,
    metadata_versions JSONB NOT NULL DEFAULT '{}'::jsonb,
    verification_status TEXT NOT NULL DEFAULT 'unverified',
    verified_by TEXT,
    verified_at TEXT,
    guest_session_id TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE INDEX idx_runs_queue_fifo ON runs(status, created_at, id);
CREATE INDEX idx_runs_pdf_sha256 ON runs(pdf_sha256);
CREATE INDEX idx_runs_document_id ON runs(document_id);

CREATE TABLE records (
    id TEXT PRIMARY KEY,
    run_id TEXT NOT NULL REFERENCES runs(id) ON DELETE CASCADE,
    candidate_key TEXT NOT NULL,
    sequence INTEGER NOT NULL,
    project TEXT,
    revision TEXT,
    author TEXT,
    drawing_date TEXT,
    module TEXT,
    module_index INTEGER,
    page_index INTEGER NOT NULL,
    fai TEXT,
    spc TEXT,
    description TEXT,
    nominal TEXT,
    usl TEXT,
    lsl TEXT,
    hundred_percent TEXT,
    dc TEXT,
    points TEXT,
    page_width INTEGER NOT NULL,
    page_height INTEGER NOT NULL,
    model_bbox TEXT NOT NULL,
    user_bbox TEXT,
    model_crop_path TEXT NOT NULL,
    user_crop_path TEXT,
    marker_bbox TEXT,
    source_page_path TEXT NOT NULL,
    crop_sha256 TEXT,
    crop_version INTEGER NOT NULL DEFAULT 0,
    extraction_status TEXT NOT NULL DEFAULT 'not_started',
    extraction_error TEXT,
    extraction_result TEXT,
    extraction_model TEXT,
    recovery_status TEXT,
    active_crop_index INTEGER NOT NULL DEFAULT 0,
    user_edited_fields TEXT NOT NULL DEFAULT '[]',
    row_version BIGINT NOT NULL DEFAULT 1,
    field_versions JSONB NOT NULL DEFAULT '{}'::jsonb,
    last_modified_by TEXT,
    last_modified_at TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    UNIQUE (run_id, page_index, candidate_key)
);

CREATE INDEX idx_records_run ON records(run_id);

CREATE TABLE crop_revisions (
    id BIGINT GENERATED BY DEFAULT AS IDENTITY PRIMARY KEY,
    record_id TEXT NOT NULL REFERENCES records(id) ON DELETE CASCADE,
    bbox TEXT NOT NULL,
    crop_path TEXT NOT NULL,
    source TEXT NOT NULL DEFAULT 'user',
    history_index INTEGER,
    crop_sha256 TEXT,
    extraction_status TEXT,
    created_at TEXT NOT NULL
);

CREATE INDEX idx_crop_revisions_record_history ON crop_revisions(record_id, history_index);

CREATE TABLE inspection_points (
    run_id TEXT NOT NULL REFERENCES runs(id) ON DELETE CASCADE,
    page_index INTEGER NOT NULL,
    candidate_key TEXT NOT NULL,
    state TEXT NOT NULL DEFAULT 'pending',
    started_tick DOUBLE PRECISION,
    PRIMARY KEY (run_id, page_index, candidate_key)
);

CREATE TABLE inspection_timing (
    run_id TEXT PRIMARY KEY REFERENCES runs(id) ON DELETE CASCADE,
    completed_in_attempt INTEGER NOT NULL DEFAULT 0,
    sample_tick DOUBLE PRECISION,
    seconds_per_point DOUBLE PRECISION
);

CREATE TABLE run_attempts (
    run_id TEXT NOT NULL REFERENCES runs(id) ON DELETE CASCADE,
    attempt_id INTEGER NOT NULL,
    concurrency_limit INTEGER NOT NULL,
    active_load INTEGER NOT NULL,
    queued_at TEXT NOT NULL,
    started_at TEXT NOT NULL,
    preprocess_seconds DOUBLE PRECISION,
    metadata_seconds DOUBLE PRECISION,
    seconds_per_point DOUBLE PRECISION,
    page_count INTEGER,
    completed_points INTEGER NOT NULL DEFAULT 0,
    finished_at TEXT,
    result TEXT,
    PRIMARY KEY (run_id, attempt_id)
);

CREATE INDEX idx_run_attempts_finished ON run_attempts(finished_at DESC);
CREATE INDEX idx_run_attempts_active ON run_attempts(finished_at) WHERE finished_at IS NULL;

CREATE TABLE deleted_candidates (
    run_id TEXT NOT NULL REFERENCES runs(id) ON DELETE CASCADE,
    page_index INTEGER NOT NULL,
    candidate_key TEXT NOT NULL,
    deleted_at TEXT NOT NULL,
    PRIMARY KEY (run_id, page_index, candidate_key)
);

CREATE TABLE page_progress (
    run_id TEXT NOT NULL REFERENCES runs(id) ON DELETE CASCADE,
    page_index INTEGER NOT NULL,
    page_width INTEGER NOT NULL,
    page_height INTEGER NOT NULL,
    overview_path TEXT,
    stage1_modules TEXT NOT NULL DEFAULT '[]',
    stage2_modules TEXT NOT NULL DEFAULT '{}',
    PRIMARY KEY (run_id, page_index)
);

CREATE TABLE active_refinements (
    run_id TEXT NOT NULL REFERENCES runs(id) ON DELETE CASCADE,
    page_index INTEGER NOT NULL,
    candidate_key TEXT NOT NULL,
    module_index INTEGER,
    fai_number TEXT,
    round_number INTEGER NOT NULL DEFAULT 0,
    bbox TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    PRIMARY KEY (run_id, page_index, candidate_key)
);

CREATE TABLE change_logs (
    id BIGINT GENERATED BY DEFAULT AS IDENTITY PRIMARY KEY,
    document_id TEXT REFERENCES documents(id) ON DELETE CASCADE,
    run_id TEXT NOT NULL REFERENCES runs(id) ON DELETE CASCADE,
    record_id TEXT,
    fai TEXT,
    actor_username TEXT NOT NULL,
    action TEXT NOT NULL,
    field_name TEXT,
    before_value TEXT,
    after_value TEXT,
    snapshot JSONB,
    data_version BIGINT NOT NULL DEFAULT 1,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX idx_change_logs_run ON change_logs(run_id, id DESC);
CREATE INDEX idx_change_logs_document ON change_logs(document_id, id DESC);
