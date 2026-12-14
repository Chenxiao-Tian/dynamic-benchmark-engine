CREATE TABLE processing_stops (
 tenant TEXT NOT NULL, scope TEXT NOT NULL, scenario_id TEXT,
 reason TEXT NOT NULL, stopped_at TEXT NOT NULL,
 PRIMARY KEY (tenant,scope), UNIQUE (tenant,scenario_id)
);
CREATE TABLE processing_receipts (
 tenant TEXT NOT NULL, scope TEXT NOT NULL, target TEXT NOT NULL,
 disposition TEXT NOT NULL, evidence_sha256 TEXT NOT NULL, recorded_at TEXT NOT NULL,
 PRIMARY KEY (tenant,scope,target),
 FOREIGN KEY (tenant,scope) REFERENCES processing_stops(tenant,scope)
);
ALTER TABLE requests ADD COLUMN scenario_scope TEXT;
CREATE INDEX requests_by_scope ON requests(tenant,scenario_scope);
