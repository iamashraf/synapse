CREATE TABLE gates (
    kind TEXT NOT NULL,
    name TEXT NOT NULL,
    version TEXT NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('queued', 'running', 'failed', 'passed')),
    version_sha TEXT NOT NULL,
    report_sha TEXT NOT NULL,
    report TEXT NOT NULL,
    catalogue_sha256 TEXT,
    floor_sha256 TEXT,
    packs_sha256 TEXT,
    at TEXT NOT NULL,
    PRIMARY KEY (kind, name, version),
    FOREIGN KEY (kind, name, version) REFERENCES versions (kind, name, version)
);

CREATE TABLE approvals (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    kind TEXT NOT NULL,
    name TEXT NOT NULL,
    version TEXT NOT NULL,
    approver TEXT NOT NULL,
    channel TEXT NOT NULL CHECK (channel IN ('browser', 'shell')),
    decision TEXT NOT NULL CHECK (decision IN ('approve', 'reject')),
    at REAL NOT NULL,
    stepup_at REAL,
    version_sha TEXT NOT NULL,
    gate_sha TEXT,
    FOREIGN KEY (kind, name, version) REFERENCES versions (kind, name, version)
);

CREATE TRIGGER approvals_immutable BEFORE UPDATE ON approvals BEGIN SELECT RAISE(ABORT, 'approval is immutable'); END;
CREATE TRIGGER approvals_no_delete BEFORE DELETE ON approvals BEGIN SELECT RAISE(ABORT, 'approval is immutable'); END;

CREATE TABLE transitions (
    seq INTEGER PRIMARY KEY AUTOINCREMENT,
    kind TEXT NOT NULL,
    name TEXT NOT NULL,
    version TEXT NOT NULL,
    from_state TEXT,
    to_state TEXT NOT NULL,
    op TEXT NOT NULL,
    actor TEXT NOT NULL,
    reason TEXT,
    at TEXT NOT NULL,
    FOREIGN KEY (kind, name, version) REFERENCES versions (kind, name, version)
);

CREATE TRIGGER transitions_immutable BEFORE UPDATE ON transitions BEGIN SELECT RAISE(ABORT, 'transition is immutable'); END;
CREATE TRIGGER transitions_no_delete BEFORE DELETE ON transitions BEGIN SELECT RAISE(ABORT, 'transition is immutable'); END;

CREATE TABLE impact_seen (
    kind TEXT NOT NULL,
    name TEXT NOT NULL,
    version TEXT NOT NULL,
    user TEXT NOT NULL,
    at TEXT NOT NULL,
    PRIMARY KEY (kind, name, version, user),
    FOREIGN KEY (kind, name, version) REFERENCES versions (kind, name, version)
);
