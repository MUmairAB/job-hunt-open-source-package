CREATE TABLE companies (
    id INTEGER PRIMARY KEY,
    name TEXT NOT NULL,
    normalized_name TEXT NOT NULL UNIQUE,
    ats_type TEXT,
    board_token TEXT,
    careers_url TEXT
);
CREATE TABLE raw_postings (
    id INTEGER PRIMARY KEY,
    source TEXT NOT NULL,
    source_id TEXT NOT NULL,
    url TEXT NOT NULL,
    fetched_at TEXT NOT NULL,
    payload_json TEXT NOT NULL,
    content_hash TEXT NOT NULL,
    UNIQUE (source, source_id, content_hash)
);
CREATE TABLE jobs (
    id INTEGER PRIMARY KEY,
    company_id INTEGER NOT NULL REFERENCES companies(id),
    title TEXT NOT NULL,
    location TEXT,
    remote_type TEXT,
    url_canonical TEXT NOT NULL UNIQUE,
    description_text TEXT NOT NULL,
    first_seen TEXT NOT NULL,
    last_seen TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'open' CHECK (status IN ('open', 'closed')),
    dedupe_cluster_id TEXT
);
CREATE TABLE job_sources (
    job_id INTEGER NOT NULL REFERENCES jobs(id),
    raw_posting_id INTEGER NOT NULL REFERENCES raw_postings(id),
    PRIMARY KEY (job_id, raw_posting_id)
);
CREATE TABLE job_fields (
    id INTEGER PRIMARY KEY,
    job_id INTEGER NOT NULL REFERENCES jobs(id),
    field TEXT NOT NULL,
    value TEXT NOT NULL,
    span_start INTEGER NOT NULL CHECK (span_start >= 0),
    span_end INTEGER NOT NULL CHECK (span_end >= span_start),
    extractor_version TEXT NOT NULL
);
CREATE TABLE skills (
    id INTEGER PRIMARY KEY,
    canonical_name TEXT NOT NULL UNIQUE,
    category TEXT
);
CREATE TABLE skill_aliases (
    alias TEXT PRIMARY KEY NOT NULL,
    skill_id INTEGER NOT NULL REFERENCES skills(id)
);
CREATE TABLE job_skills (
    job_id INTEGER NOT NULL REFERENCES jobs(id),
    skill_id INTEGER NOT NULL REFERENCES skills(id),
    level TEXT NOT NULL CHECK (level IN ('must', 'nice')),
    span_start INTEGER NOT NULL CHECK (span_start >= 0),
    span_end INTEGER NOT NULL CHECK (span_end >= span_start),
    PRIMARY KEY (job_id, skill_id, level, span_start, span_end)
);
CREATE TABLE evidence (
    id TEXT PRIMARY KEY NOT NULL CHECK (
        length(id) >= 6 AND substr(id, 1, 3) = 'EV-'
        AND substr(id, 4) NOT GLOB '*[^0-9]*'
    ),
    source TEXT NOT NULL CHECK (source IN ('cv', 'github', 'portfolio', 'linkedin', 'note')),
    text TEXT NOT NULL,
    url TEXT,
    date TEXT
);
CREATE TABLE evidence_skills (
    evidence_id TEXT NOT NULL REFERENCES evidence(id),
    skill_id INTEGER NOT NULL REFERENCES skills(id),
    PRIMARY KEY (evidence_id, skill_id)
);
CREATE TABLE connections (
    id INTEGER PRIMARY KEY,
    name TEXT NOT NULL,
    company_raw TEXT,
    company_id INTEGER REFERENCES companies(id),
    position TEXT,
    connected_on TEXT
);
CREATE TABLE user_labels (
    job_id INTEGER PRIMARY KEY REFERENCES jobs(id),
    label TEXT NOT NULL CHECK (label IN ('interested', 'not')),
    reason TEXT,
    created_at TEXT NOT NULL
);
CREATE TABLE applications (
    id INTEGER PRIMARY KEY,
    job_id INTEGER NOT NULL REFERENCES jobs(id),
    mode TEXT NOT NULL DEFAULT 'manual' CHECK (mode IN ('manual', 'assisted', 'auto')),
    status TEXT NOT NULL,
    applied_at TEXT,
    channel TEXT
);
CREATE TABLE emails (
    id INTEGER PRIMARY KEY,
    message_id TEXT NOT NULL UNIQUE,
    "from" TEXT NOT NULL,
    subject TEXT NOT NULL,
    date TEXT NOT NULL,
    body_text TEXT NOT NULL,
    class TEXT CHECK (class IN ('received', 'assessment', 'interview', 'rejection', 'offer', 'other')),
    class_confidence REAL CHECK (class_confidence BETWEEN 0 AND 1)
);
CREATE TABLE application_events (
    id INTEGER PRIMARY KEY,
    application_id INTEGER NOT NULL REFERENCES applications(id),
    type TEXT NOT NULL,
    email_id INTEGER REFERENCES emails(id),
    occurred_at TEXT NOT NULL
);
CREATE TABLE drafts (
    id INTEGER PRIMARY KEY,
    job_id INTEGER NOT NULL REFERENCES jobs(id),
    kind TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE TABLE draft_sentences (
    draft_id INTEGER NOT NULL REFERENCES drafts(id),
    idx INTEGER NOT NULL CHECK (idx >= 0),
    text TEXT NOT NULL,
    evidence_ids TEXT NOT NULL DEFAULT '[]',
    supported INTEGER NOT NULL DEFAULT 0 CHECK (supported IN (0, 1)),
    PRIMARY KEY (draft_id, idx)
);
CREATE TABLE answer_bank (
    question_pattern TEXT PRIMARY KEY NOT NULL,
    answer TEXT NOT NULL,
    is_legal INTEGER NOT NULL DEFAULT 0 CHECK (is_legal IN (0, 1)),
    approved_by_user INTEGER NOT NULL DEFAULT 0 CHECK (approved_by_user IN (0, 1))
);
CREATE TABLE submissions (
    id INTEGER PRIMARY KEY,
    application_id INTEGER NOT NULL REFERENCES applications(id),
    mode TEXT NOT NULL CHECK (mode IN ('manual', 'assisted', 'auto')),
    form_snapshot_path TEXT NOT NULL,
    screenshot_path TEXT NOT NULL,
    answers_json TEXT NOT NULL,
    submitted_at TEXT NOT NULL
);
CREATE TABLE agent_runs (
    run_id TEXT PRIMARY KEY NOT NULL,
    question TEXT NOT NULL,
    steps INTEGER NOT NULL DEFAULT 0 CHECK (steps >= 0)
);
CREATE TABLE tool_calls (
    id INTEGER PRIMARY KEY,
    run_id TEXT NOT NULL REFERENCES agent_runs(run_id),
    tool TEXT NOT NULL,
    args_json TEXT NOT NULL,
    result_summary TEXT,
    latency_ms REAL CHECK (latency_ms >= 0),
    error TEXT
);
CREATE INDEX jobs_company ON jobs(company_id);
CREATE INDEX jobs_status_last_seen ON jobs(status, last_seen);
CREATE INDEX jobs_dedupe_cluster ON jobs(dedupe_cluster_id);
CREATE INDEX raw_postings_source_id ON raw_postings(source, source_id);
CREATE INDEX job_sources_raw_posting ON job_sources(raw_posting_id);
CREATE INDEX job_fields_job_field ON job_fields(job_id, field);
CREATE INDEX skill_aliases_skill ON skill_aliases(skill_id);
CREATE INDEX job_skills_skill ON job_skills(skill_id);
CREATE INDEX evidence_skills_skill ON evidence_skills(skill_id);
CREATE INDEX connections_company ON connections(company_id);
CREATE INDEX applications_job ON applications(job_id);
CREATE INDEX application_events_application ON application_events(application_id, occurred_at);
CREATE INDEX application_events_email ON application_events(email_id);
CREATE INDEX drafts_job ON drafts(job_id);
CREATE INDEX submissions_application ON submissions(application_id);
CREATE INDEX tool_calls_run ON tool_calls(run_id);
