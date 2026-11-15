ALTER TABLE evidence ADD COLUMN source_ref TEXT;
ALTER TABLE evidence ADD COLUMN context TEXT;
ALTER TABLE evidence ADD COLUMN review_status TEXT NOT NULL DEFAULT 'pending'
    CHECK (review_status IN ('pending', 'confirmed', 'rejected', 'withdrawn'));
ALTER TABLE evidence ADD COLUMN imported_at TEXT;
CREATE UNIQUE INDEX evidence_source_ref ON evidence(source, source_ref) WHERE source_ref IS NOT NULL;
