ALTER TABLE skills ADD COLUMN review_status TEXT NOT NULL DEFAULT 'approved'
    CHECK (review_status IN ('approved', 'pending', 'rejected'));
-- Skills are stored per extractor version, like job_fields. Rows written before
-- versioning keep a marker rather than an invented version.
CREATE TABLE job_skills_versioned (
    job_id INTEGER NOT NULL REFERENCES jobs(id),
    skill_id INTEGER NOT NULL REFERENCES skills(id),
    level TEXT NOT NULL CHECK (level IN ('must', 'nice')),
    span_start INTEGER NOT NULL CHECK (span_start >= 0),
    span_end INTEGER NOT NULL CHECK (span_end >= span_start),
    extractor_version TEXT NOT NULL,
    PRIMARY KEY (job_id, skill_id, level, span_start, span_end, extractor_version)
);
INSERT INTO job_skills_versioned
    (job_id, skill_id, level, span_start, span_end, extractor_version)
SELECT job_id, skill_id, level, span_start, span_end, 'unversioned' FROM job_skills;
DROP TABLE job_skills;
ALTER TABLE job_skills_versioned RENAME TO job_skills;
