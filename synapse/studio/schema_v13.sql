-- one name for the claim count of every queue: gates, proposal_requests and studio_jobs all say attempts
ALTER TABLE studio_jobs RENAME COLUMN attempt TO attempts;
