CREATE TABLE job_board_states (
    job_id INTEGER NOT NULL REFERENCES jobs(id),
    source TEXT NOT NULL CHECK (source IN ('greenhouse', 'lever', 'ashby')),
    board_token TEXT NOT NULL,
    missed_fetches INTEGER NOT NULL DEFAULT 0 CHECK (missed_fetches >= 0),
    status TEXT NOT NULL DEFAULT 'open' CHECK (status IN ('open', 'closed')),
    PRIMARY KEY (job_id, source, board_token)
);
-- The previous job-level counter is attributable only when one board supplied
-- the job. Merged jobs start every board at zero and reopen, because a shared
-- count cannot be split between boards and may have closed the job early.
WITH boards AS (
    SELECT DISTINCT job_sources.job_id AS job_id, raw_postings.source AS source,
        json_extract(raw_postings.source_id, '$[0]') AS board_token
    FROM job_sources
    JOIN raw_postings ON raw_postings.id = job_sources.raw_posting_id
    WHERE raw_postings.source IN ('greenhouse', 'lever', 'ashby')
        AND json_valid(raw_postings.source_id)
        AND json_type(raw_postings.source_id, '$[0]') = 'text'
),
board_counts AS (
    SELECT job_id, COUNT(*) AS board_count FROM boards GROUP BY job_id
)
INSERT INTO job_board_states (job_id, source, board_token, missed_fetches, status)
SELECT boards.job_id, boards.source, boards.board_token,
    CASE WHEN board_counts.board_count = 1 THEN jobs.missed_fetches ELSE 0 END,
    CASE WHEN board_counts.board_count = 1 THEN jobs.status ELSE 'open' END
FROM boards
JOIN board_counts ON board_counts.job_id = boards.job_id
JOIN jobs ON jobs.id = boards.job_id;
UPDATE jobs SET status = 'open', missed_fetches = 0, closed_at = NULL
WHERE id IN (
    SELECT job_id FROM job_board_states GROUP BY job_id HAVING COUNT(*) > 1
);
