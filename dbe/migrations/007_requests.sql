CREATE TABLE r3_mobile_requests (
 tenant TEXT NOT NULL,
 token_hash TEXT NOT NULL,
 choice_hash TEXT NOT NULL,
 PRIMARY KEY (tenant,token_hash)
);
