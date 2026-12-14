ALTER TABLE jobs ADD COLUMN snapshot_cursor TEXT;
CREATE INDEX IF NOT EXISTS expired_lease ON jobs(tenant,lease_until) WHERE status='running';
