-- claims of a lapsed running job, so a job that kills its worker is failed after a few tries, not run forever
ALTER TABLE gates ADD COLUMN attempts INTEGER NOT NULL DEFAULT 0;
ALTER TABLE proposal_requests ADD COLUMN attempts INTEGER NOT NULL DEFAULT 0;
