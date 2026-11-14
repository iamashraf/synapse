CREATE TABLE assistant_sessions (
    id TEXT PRIMARY KEY,
    user TEXT NOT NULL,
    role TEXT NOT NULL,
    status TEXT NOT NULL,
    turns INTEGER NOT NULL DEFAULT 0,
    tokens INTEGER NOT NULL DEFAULT 0,
    misuse INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    last_at TEXT NOT NULL
);

CREATE TABLE assistant_messages (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    session TEXT NOT NULL REFERENCES assistant_sessions(id),
    role TEXT NOT NULL CHECK (role IN ('admin', 'assistant', 'tool')),
    payload TEXT NOT NULL,
    at TEXT NOT NULL
);

CREATE TABLE assistant_proposals (
    id TEXT PRIMARY KEY,
    session TEXT NOT NULL REFERENCES assistant_sessions(id),
    kind TEXT NOT NULL,
    name TEXT NOT NULL,
    base_rev INTEGER,
    body TEXT NOT NULL,
    diff TEXT NOT NULL,
    risk TEXT NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('staged', 'accepted', 'rejected', 'invalid')),
    issues TEXT NOT NULL,
    created_at TEXT NOT NULL
);

ALTER TABLE drafts ADD COLUMN proposed_by TEXT;
