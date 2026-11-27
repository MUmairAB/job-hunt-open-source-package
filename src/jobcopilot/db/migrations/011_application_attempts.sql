CREATE TABLE application_attempts (
    id INTEGER PRIMARY KEY,
    job_id INTEGER NOT NULL REFERENCES jobs(id),
    application_id INTEGER NOT NULL REFERENCES applications(id),
    target_identity TEXT NOT NULL,
    retry_identity TEXT NOT NULL,
    idempotency_key TEXT NOT NULL,
    mode TEXT NOT NULL CHECK (mode = 'auto'),
    status TEXT NOT NULL CHECK (status IN ('reserved', 'submitted', 'uncertain', 'aborted')),
    action_started INTEGER NOT NULL DEFAULT 0 CHECK (action_started IN (0, 1)),
    session_id TEXT NOT NULL,
    form_hash TEXT NOT NULL,
    answers_hash TEXT NOT NULL,
    source_hash TEXT NOT NULL,
    form_snapshot_path TEXT NOT NULL,
    screenshot_path TEXT NOT NULL,
    screenshot_hash TEXT NOT NULL,
    answers_path TEXT NOT NULL,
    answers_json TEXT NOT NULL,
    reserved_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    outcome_snapshot_path TEXT,
    outcome_snapshot_hash TEXT,
    outcome_screenshot_path TEXT,
    outcome_screenshot_hash TEXT,
    submission_id INTEGER UNIQUE REFERENCES submissions(id),
    CHECK ((status = 'submitted') = (submission_id IS NOT NULL)),
    CHECK (status != 'submitted' OR action_started = 1),
    CHECK (status != 'aborted' OR action_started = 0)
);
CREATE UNIQUE INDEX application_attempts_active_key ON application_attempts(idempotency_key)
    WHERE status != 'aborted';
CREATE UNIQUE INDEX application_attempts_active_target ON application_attempts(retry_identity)
    WHERE status != 'aborted';
CREATE UNIQUE INDEX application_attempts_active_job ON application_attempts(job_id)
    WHERE status != 'aborted';
CREATE INDEX application_attempts_job ON application_attempts(job_id, status);
CREATE INDEX application_attempts_reserved ON application_attempts(reserved_at, status);
