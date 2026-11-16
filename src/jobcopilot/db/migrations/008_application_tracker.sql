-- Tracker storage. Only job-related email is stored. No code wrote
-- applications before this version, so the table is rebuilt to let an
-- application name its employer and title without a stored job.
ALTER TABLE emails ADD COLUMN sender_name TEXT;
ALTER TABLE emails ADD COLUMN thread_key TEXT;
ALTER TABLE emails ADD COLUMN class_source TEXT CHECK (class_source IN ('rule', 'model', 'owner'));
ALTER TABLE emails ADD COLUMN imported_at TEXT;
CREATE INDEX emails_thread ON emails(thread_key);
CREATE TABLE applications_tracked (
    id INTEGER PRIMARY KEY,
    job_id INTEGER REFERENCES jobs(id),
    company TEXT,
    title TEXT,
    mode TEXT NOT NULL DEFAULT 'manual' CHECK (mode IN ('manual', 'assisted', 'auto')),
    status TEXT NOT NULL,
    applied_at TEXT,
    channel TEXT,
    CHECK (job_id IS NOT NULL OR company IS NOT NULL)
);
INSERT INTO applications_tracked (id, job_id, mode, status, applied_at, channel)
SELECT id, job_id, mode, status, applied_at, channel FROM applications;
DROP TABLE applications;
ALTER TABLE applications_tracked RENAME TO applications;
-- One event per email keeps repeated imports idempotent.
DROP INDEX application_events_email;
CREATE UNIQUE INDEX application_events_email ON application_events(email_id)
    WHERE email_id IS NOT NULL;
