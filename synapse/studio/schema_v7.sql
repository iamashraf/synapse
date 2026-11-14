CREATE TABLE assistant_gate_requests (
    id TEXT PRIMARY KEY,
    session TEXT NOT NULL REFERENCES assistant_sessions(id),
    kind TEXT NOT NULL,
    name TEXT NOT NULL,
    version TEXT NOT NULL,
    version_sha TEXT NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('staged', 'confirmed')),
    confirmed_by TEXT,
    created_at TEXT NOT NULL
);
