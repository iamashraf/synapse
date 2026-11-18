CREATE TABLE studio_jobs (
    id TEXT PRIMARY KEY,
    session TEXT NOT NULL REFERENCES assistant_sessions(id),
    message_id INTEGER NOT NULL,
    kind TEXT NOT NULL,
    status TEXT NOT NULL,
    attempt INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    UNIQUE (session, message_id)
);
