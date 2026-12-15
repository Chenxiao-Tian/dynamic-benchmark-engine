CREATE TABLE r3_policies (
 tenant TEXT NOT NULL,
 scene TEXT NOT NULL,
 version TEXT NOT NULL,
 ordinal INTEGER NOT NULL CHECK (ordinal > 0),
 status TEXT NOT NULL CHECK (status IN ('draft','requested','approved','superseded')),
 config TEXT NOT NULL,
 base_version TEXT,
 rollback_of TEXT,
 created_at TEXT NOT NULL,
 creator TEXT NOT NULL,
 requester TEXT,
 approver TEXT,
 token_hash TEXT NOT NULL,
 PRIMARY KEY (tenant,scene,version),
 UNIQUE (tenant,scene,ordinal),
 UNIQUE (tenant,scene,token_hash),
 CHECK (approver IS NULL OR (requester IS NOT NULL AND creator<>approver AND requester<>approver)),
 FOREIGN KEY (tenant,scene,base_version) REFERENCES r3_policies(tenant,scene,version),
 FOREIGN KEY (tenant,scene,rollback_of) REFERENCES r3_policies(tenant,scene,version)
);

CREATE UNIQUE INDEX r3_active ON r3_policies (tenant,scene) WHERE status='approved';

CREATE TABLE r3_trials (
 tenant TEXT NOT NULL,
 scene TEXT NOT NULL,
 token TEXT NOT NULL,
 version TEXT NOT NULL,
 base_version TEXT,
 state TEXT NOT NULL,
 results TEXT NOT NULL,
 created_at TEXT NOT NULL,
 PRIMARY KEY (tenant,scene,token)
);

CREATE TABLE r3_tasks (
 tenant TEXT NOT NULL,
 task_id TEXT NOT NULL,
 revision INTEGER NOT NULL CHECK (revision > 0),
 previous INTEGER,
 scene TEXT NOT NULL,
 principal TEXT NOT NULL,
 recipient TEXT NOT NULL,
 entity TEXT NOT NULL,
 purpose TEXT NOT NULL,
 policy_version TEXT NOT NULL,
 grant_version TEXT NOT NULL,
 snapshot_id TEXT NOT NULL,
 trace_id TEXT NOT NULL,
 version TEXT NOT NULL,
 event_hash TEXT NOT NULL,
 request_hash TEXT NOT NULL,
 at TEXT NOT NULL,
 status TEXT NOT NULL CHECK (status IN ('waiting','clarify','unchanged','abstain','blocked','ready')),
 reason TEXT NOT NULL,
 plan_id TEXT NOT NULL DEFAULT '',
 decision_id TEXT NOT NULL DEFAULT '',
 invalidated INTEGER NOT NULL DEFAULT 0 CHECK (invalidated IN (0,1)),
 invalid_reason TEXT NOT NULL DEFAULT '',
 recorded_at TEXT NOT NULL,
 PRIMARY KEY (tenant,task_id,revision),
 UNIQUE (tenant,task_id,event_hash),
 UNIQUE (tenant,task_id,revision,scene,principal,recipient,entity,purpose),
 CHECK ((revision=1 AND previous IS NULL) OR (previous IS NOT NULL AND previous=revision-1)),
 CHECK (status<>'ready' OR (plan_id<>'' AND decision_id<>'')),
 FOREIGN KEY (tenant,task_id,previous,scene,principal,recipient,entity,purpose)
 REFERENCES r3_tasks(tenant,task_id,revision,scene,principal,recipient,entity,purpose) ON DELETE CASCADE
);

CREATE UNIQUE INDEX r3_current ON r3_tasks (tenant,task_id) WHERE invalidated=0;
CREATE INDEX r3_summary ON r3_tasks (tenant,scene,policy_version);

CREATE TABLE r3_outbox (
 tenant TEXT NOT NULL,
 delivery_id TEXT NOT NULL,
 task_id TEXT NOT NULL,
 revision INTEGER NOT NULL,
 projection_hash TEXT NOT NULL,
 status TEXT NOT NULL CHECK (status IN ('queued','claimed','dispatched','unknown','received','succeeded','failed','corrected','invalidated')),
 attempts INTEGER NOT NULL DEFAULT 0,
 lease_hash TEXT,
 lease_until DOUBLE PRECISION,
 invalidated INTEGER NOT NULL DEFAULT 0 CHECK (invalidated IN (0,1)),
 reason TEXT NOT NULL DEFAULT '',
 created_at TEXT NOT NULL,
 PRIMARY KEY (tenant,delivery_id),
 UNIQUE (tenant,task_id,revision),
 FOREIGN KEY (tenant,task_id,revision) REFERENCES r3_tasks(tenant,task_id,revision) ON DELETE CASCADE
);

CREATE TABLE r3_receipts (
 tenant TEXT NOT NULL,
 delivery_id TEXT NOT NULL,
 receipt_hash TEXT NOT NULL,
 status TEXT NOT NULL CHECK (status IN ('received','succeeded','failed','corrected')),
 recorded_at TEXT NOT NULL,
 PRIMARY KEY (tenant,receipt_hash),
 FOREIGN KEY (tenant,delivery_id) REFERENCES r3_outbox(tenant,delivery_id) ON DELETE CASCADE
);

CREATE TABLE r3_local (
 tenant TEXT NOT NULL,
 delivery_id TEXT NOT NULL,
 received_at TEXT NOT NULL,
 disposed_at TEXT,
 PRIMARY KEY (tenant,delivery_id),
 FOREIGN KEY (tenant,delivery_id) REFERENCES r3_outbox(tenant,delivery_id) ON DELETE CASCADE
);

CREATE TABLE r3_events (
 tenant TEXT NOT NULL,
 task_id TEXT NOT NULL,
 revision INTEGER NOT NULL,
 seq INTEGER NOT NULL,
 stage TEXT NOT NULL,
 status TEXT NOT NULL,
 reason TEXT NOT NULL,
 elapsed_ms INTEGER NOT NULL CHECK (elapsed_ms >= 0),
 event_at TEXT NOT NULL,
 recorded_at TEXT NOT NULL,
 PRIMARY KEY (tenant,task_id,revision,seq),
 FOREIGN KEY (tenant,task_id,revision) REFERENCES r3_tasks(tenant,task_id,revision) ON DELETE CASCADE
);
