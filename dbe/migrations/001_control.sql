CREATE TABLE IF NOT EXISTS scenarios (
 tenant TEXT NOT NULL, id TEXT NOT NULL, revision INTEGER NOT NULL CHECK (revision > 0),
 created_at TEXT NOT NULL, digest TEXT NOT NULL, body TEXT NOT NULL,
 PRIMARY KEY (tenant,id,revision)
);
CREATE TABLE IF NOT EXISTS deliveries (
 tenant TEXT NOT NULL, scenario_id TEXT NOT NULL, revision INTEGER NOT NULL,
 delivery TEXT NOT NULL, proof TEXT NOT NULL, received_at TEXT NOT NULL, digest TEXT NOT NULL,
 PRIMARY KEY (tenant,scenario_id,revision,delivery),
 FOREIGN KEY (tenant,scenario_id,revision) REFERENCES scenarios(tenant,id,revision) ON DELETE CASCADE
);
CREATE TABLE IF NOT EXISTS releases (
 tenant TEXT NOT NULL, id TEXT NOT NULL, scenario_id TEXT NOT NULL, revision INTEGER NOT NULL,
 created_at TEXT NOT NULL, status TEXT NOT NULL CHECK(status IN ('active','superseded','withdrawn')),
 summary TEXT NOT NULL, body TEXT NOT NULL,
 PRIMARY KEY (tenant,id),
 FOREIGN KEY (tenant,scenario_id,revision) REFERENCES scenarios(tenant,id,revision) ON DELETE CASCADE
);
CREATE TABLE IF NOT EXISTS jobs (
 tenant TEXT NOT NULL, id TEXT NOT NULL, release_id TEXT NOT NULL,
 candidate TEXT NOT NULL, adapter TEXT NOT NULL, created_at TEXT NOT NULL,
 status TEXT NOT NULL CHECK (status IN ('queued','running','cancelled','failed','dead','completed')),
 total INTEGER NOT NULL, progress INTEGER NOT NULL DEFAULT 0, error TEXT,
 generation INTEGER NOT NULL DEFAULT 0, lease_until DOUBLE PRECISION, worker TEXT,
 report TEXT, seal TEXT, cost DOUBLE PRECISION NOT NULL DEFAULT 0,
 PRIMARY KEY(tenant,id),
 FOREIGN KEY (tenant,release_id) REFERENCES releases(tenant,id) ON DELETE CASCADE
);
CREATE TABLE IF NOT EXISTS checkpoints (
 tenant TEXT NOT NULL, job_id TEXT NOT NULL, generation INTEGER NOT NULL, item TEXT NOT NULL,
 created_at TEXT NOT NULL, body TEXT NOT NULL, seal TEXT NOT NULL,
 PRIMARY KEY(tenant,job_id,generation,item),
 FOREIGN KEY (tenant,job_id) REFERENCES jobs(tenant,id) ON DELETE CASCADE
);
CREATE TABLE IF NOT EXISTS registrations (
 tenant TEXT NOT NULL, name TEXT NOT NULL, adapter TEXT NOT NULL,
 PRIMARY KEY(tenant,name)
);
CREATE TABLE IF NOT EXISTS audit (
 tenant TEXT NOT NULL, seq INTEGER NOT NULL, at TEXT NOT NULL, action TEXT NOT NULL,
 object_id TEXT NOT NULL, reason TEXT NOT NULL, prev TEXT NOT NULL, hash TEXT NOT NULL,
 PRIMARY KEY(tenant,seq)
);
CREATE TABLE IF NOT EXISTS requests (
 tenant TEXT NOT NULL, key_hash TEXT NOT NULL, digest TEXT NOT NULL, result TEXT NOT NULL,
 PRIMARY KEY(tenant,key_hash)
);
CREATE TABLE IF NOT EXISTS reviews (
 tenant TEXT NOT NULL, scenario_id TEXT NOT NULL, revision INTEGER NOT NULL,
 item TEXT NOT NULL, decision TEXT NOT NULL, reason TEXT NOT NULL, at TEXT NOT NULL,
 PRIMARY KEY(tenant,scenario_id,revision,item,at),
 FOREIGN KEY (tenant,scenario_id,revision) REFERENCES scenarios(tenant,id,revision) ON DELETE CASCADE
);
