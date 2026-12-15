CREATE TABLE r3_withdrawals (
 tenant TEXT NOT NULL,
 task_id TEXT NOT NULL,
 scope_hash TEXT NOT NULL,
 event_hash TEXT NOT NULL,
 PRIMARY KEY (tenant,task_id,scope_hash,event_hash)
);
