-- studio_env also holds the canary pointer: its share of calls (percent) and the call ids that always get it
CREATE TABLE studio_env_v10 (
    kind TEXT NOT NULL,
    name TEXT NOT NULL,
    env TEXT NOT NULL CHECK (env IN ('test', 'canary')),
    version TEXT NOT NULL,
    sha256 TEXT NOT NULL,
    promoted_by TEXT NOT NULL,
    at TEXT NOT NULL,
    share INTEGER NOT NULL DEFAULT 0 CHECK (share BETWEEN 0 AND 100),
    calls TEXT NOT NULL DEFAULT '[]',
    PRIMARY KEY (kind, name, env),
    FOREIGN KEY (kind, name, version) REFERENCES versions (kind, name, version)
);
INSERT INTO studio_env_v10 (kind, name, env, version, sha256, promoted_by, at) SELECT * FROM studio_env;
DROP TABLE studio_env;
ALTER TABLE studio_env_v10 RENAME TO studio_env;
