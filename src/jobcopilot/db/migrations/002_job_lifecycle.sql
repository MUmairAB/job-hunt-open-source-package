ALTER TABLE jobs ADD COLUMN missed_fetches INTEGER NOT NULL DEFAULT 0
    CHECK (missed_fetches >= 0);
ALTER TABLE jobs ADD COLUMN closed_at TEXT;
CREATE TABLE board_observations (
    source TEXT NOT NULL CHECK (source IN ('greenhouse', 'lever', 'ashby')),
    board_token TEXT NOT NULL,
    region TEXT NOT NULL DEFAULT 'global' CHECK (region IN ('global', 'eu')),
    observed_at TEXT NOT NULL,
    posting_count INTEGER NOT NULL CHECK (posting_count >= 0),
    PRIMARY KEY (source, board_token, observed_at)
);
