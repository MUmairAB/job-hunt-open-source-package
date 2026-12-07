CREATE TABLE extension_pairing_codes (
    id INTEGER PRIMARY KEY,
    code_hash TEXT NOT NULL UNIQUE CHECK (
        length(code_hash) = 64 AND code_hash NOT GLOB '*[^0-9a-f]*'
    ),
    created_at TEXT NOT NULL,
    expires_at TEXT NOT NULL,
    failed_attempts INTEGER NOT NULL DEFAULT 0 CHECK (failed_attempts >= 0),
    redeemed_at TEXT
);

CREATE TABLE extension_clients (
    id INTEGER PRIMARY KEY,
    origin TEXT NOT NULL CHECK (origin GLOB 'chrome-extension://*'),
    token_hash TEXT NOT NULL UNIQUE CHECK (
        length(token_hash) = 64 AND token_hash NOT GLOB '*[^0-9a-f]*'
    ),
    created_at TEXT NOT NULL,
    last_used_at TEXT,
    revoked_at TEXT
);
