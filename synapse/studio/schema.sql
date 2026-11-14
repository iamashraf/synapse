CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);

CREATE TABLE drafts (
    kind TEXT NOT NULL,
    name TEXT NOT NULL,
    rev INTEGER NOT NULL,
    body TEXT NOT NULL,
    updated_by TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    last_validation TEXT,
    PRIMARY KEY (kind, name)
);

CREATE TABLE versions (
    kind TEXT NOT NULL,
    name TEXT NOT NULL,
    version TEXT NOT NULL,
    parent TEXT,
    sha256 TEXT NOT NULL,
    body TEXT NOT NULL,
    locks TEXT,
    compiled_sha256 TEXT,
    state TEXT NOT NULL CHECK (state IN ('candidate', 'active', 'retired', 'rejected')),
    retired_reason TEXT,
    disabled INTEGER NOT NULL DEFAULT 0,
    created_by TEXT NOT NULL,
    created_at TEXT NOT NULL,
    PRIMARY KEY (kind, name, version)
);

CREATE UNIQUE INDEX one_active_per_name ON versions (kind, name) WHERE state = 'active';

CREATE TRIGGER versions_immutable BEFORE UPDATE OF kind, name, version, parent, sha256, body, locks, compiled_sha256,
    created_by, created_at ON versions
BEGIN
    SELECT RAISE(ABORT, 'version is immutable');
END;

CREATE TRIGGER versions_no_delete BEFORE DELETE ON versions
BEGIN
    SELECT RAISE(ABORT, 'version is immutable');
END;
