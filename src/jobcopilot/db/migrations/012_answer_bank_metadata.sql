CREATE TABLE answer_bank_metadata (
    question_pattern TEXT PRIMARY KEY NOT NULL REFERENCES answer_bank(question_pattern)
        ON UPDATE CASCADE ON DELETE CASCADE,
    answer_kind TEXT NOT NULL CHECK (answer_kind IN ('scalar', 'choices')),
    content_fingerprint TEXT NOT NULL CHECK (
        length(content_fingerprint) = 64 AND content_fingerprint NOT GLOB '*[^0-9a-f]*'
    )
);

CREATE TRIGGER revoke_answer_after_metadata_delete
AFTER DELETE ON answer_bank_metadata
BEGIN
    UPDATE answer_bank SET approved_by_user = 0
    WHERE question_pattern = OLD.question_pattern;
END;
