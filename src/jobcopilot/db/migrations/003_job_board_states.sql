CREATE TABLE job_board_states (
    job_id INTEGER NOT NULL REFERENCES jobs(id),
    source TEXT NOT NULL CHECK (source IN ('greenhouse', 'lever', 'ashby')),
    board_token TEXT NOT NULL,
    missed_fetches INTEGER NOT NULL DEFAULT 0 CHECK (missed_fetches >= 0),
    status TEXT NOT NULL DEFAULT 'open' CHECK (status IN ('open', 'closed')),
    PRIMARY KEY (job_id, source, board_token)
);
INSERT OR IGNORE INTO job_board_states (job_id, source, board_token, missed_fetches, status)
SELECT DISTINCT jobs.id, raw_postings.source, json_extract(raw_postings.source_id, '$[0]'),
    jobs.missed_fetches, jobs.status
FROM jobs
JOIN job_sources ON job_sources.job_id = jobs.id
JOIN raw_postings ON raw_postings.id = job_sources.raw_posting_id
WHERE raw_postings.source IN ('greenhouse', 'lever', 'ashby')
    AND json_valid(raw_postings.source_id)
    AND json_type(raw_postings.source_id, '$[0]') = 'text';
