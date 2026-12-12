CREATE INDEX IF NOT EXISTS by_event ON deliveries(tenant,scenario_id,proof);
CREATE UNIQUE INDEX IF NOT EXISTS active_release ON releases(tenant,scenario_id) WHERE status='active';
CREATE INDEX IF NOT EXISTS queue ON jobs(tenant,status,created_at);
CREATE INDEX IF NOT EXISTS history ON jobs(tenant,release_id);
CREATE INDEX IF NOT EXISTS edition ON releases(tenant,scenario_id,revision);
