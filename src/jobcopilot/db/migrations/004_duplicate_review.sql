ALTER TABLE job_sources ADD COLUMN match_reason TEXT CHECK (
    match_reason IS NULL OR match_reason IN (
        'new_job', 'provider_identity', 'canonical_url', 'employer_requisition'
    )
);
CREATE TABLE duplicate_candidates (
    job_id INTEGER NOT NULL REFERENCES jobs(id),
    other_job_id INTEGER NOT NULL REFERENCES jobs(id),
    reason TEXT NOT NULL,
    method_version TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'pending' CHECK (status IN ('pending', 'duplicate', 'distinct')),
    detected_at TEXT NOT NULL,
    PRIMARY KEY (job_id, other_job_id),
    CHECK (job_id < other_job_id)
);
