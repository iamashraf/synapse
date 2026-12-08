-- the console's "propose improvement": the findings a staff member queued for one agent, until studio-assistant reports
CREATE TABLE proposal_requests (
    name TEXT PRIMARY KEY,
    findings TEXT NOT NULL,
    requested_by TEXT NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('queued', 'running', 'done', 'failed')),
    at TEXT NOT NULL
);
