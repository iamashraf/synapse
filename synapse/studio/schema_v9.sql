CREATE TABLE studio_env (
    kind TEXT NOT NULL,
    name TEXT NOT NULL,
    env TEXT NOT NULL CHECK (env = 'test'),
    version TEXT NOT NULL,
    sha256 TEXT NOT NULL,
    promoted_by TEXT NOT NULL,
    at TEXT NOT NULL,
    PRIMARY KEY (kind, name, env),
    FOREIGN KEY (kind, name, version) REFERENCES versions (kind, name, version)
);
