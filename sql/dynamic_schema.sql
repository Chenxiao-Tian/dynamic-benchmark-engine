-- Totem dynamic benchmark persistence v1.1 (fresh installation).
-- Additive objects only. The existing TB-001/v1 and legacy tables are untouched.
-- Apply once in a transaction through the migration runner. No server file I/O.
-- All functions use caller privileges. No SECURITY DEFINER, no client grants.

-- Schema visibility is necessary for the new server-only object grants below.
-- Existing legacy tables/functions retain their own independent revoked grants.
GRANT USAGE ON SCHEMA totem_benchmark, totem_benchmark_private TO service_role;

CREATE TABLE totem_benchmark_private.dynamic_component_versions (
  component_id text NOT NULL CHECK (length(component_id)>0),
  version text NOT NULL CHECK (length(version)>0),
  payload jsonb NOT NULL CHECK (jsonb_typeof(payload)='object'),
  sha256 text NOT NULL CHECK (sha256 ~ '^[0-9a-f]{64}$'),
  created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
  PRIMARY KEY(component_id,version)
);
CREATE TABLE totem_benchmark_private.dynamic_recipe_versions (
  recipe_id text NOT NULL CHECK (length(recipe_id)>0),
  version text NOT NULL CHECK (length(version)>0),
  payload jsonb NOT NULL CHECK (jsonb_typeof(payload)='object'),
  sha256 text NOT NULL CHECK (sha256 ~ '^[0-9a-f]{64}$'),
  created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
  PRIMARY KEY(recipe_id,version)
);
CREATE TABLE totem_benchmark.dynamic_instances (
  instance_id text PRIMARY KEY CHECK (length(instance_id)>0),
  schema_version text NOT NULL CHECK (length(schema_version)>0),
  world jsonb NOT NULL CHECK (jsonb_typeof(world)='object'),
  public_sha256 text NOT NULL CHECK (public_sha256 ~ '^[0-9a-f]{64}$'),
  created_at timestamptz NOT NULL DEFAULT clock_timestamp()
);
CREATE TABLE totem_benchmark_private.dynamic_instance_artifacts (
  instance_id text PRIMARY KEY REFERENCES totem_benchmark.dynamic_instances(instance_id),
  recipe_id text NOT NULL,
  recipe_version text NOT NULL,
  metadata jsonb NOT NULL CHECK (jsonb_typeof(metadata)='object'),
  environment jsonb NOT NULL CHECK (jsonb_typeof(environment)='object'),
  gold jsonb NOT NULL CHECK (jsonb_typeof(gold)='object'),
  private_sha256 text NOT NULL CHECK (private_sha256 ~ '^[0-9a-f]{64}$'),
  instance_sha256 text NOT NULL CHECK (instance_sha256 ~ '^[0-9a-f]{64}$'),
  FOREIGN KEY(recipe_id,recipe_version) REFERENCES totem_benchmark_private.dynamic_recipe_versions(recipe_id,version)
);
CREATE INDEX dynamic_instance_artifacts_recipe_idx
  ON totem_benchmark_private.dynamic_instance_artifacts(recipe_id,recipe_version);
CREATE TABLE totem_benchmark_private.dynamic_suite_versions (
  suite_id text NOT NULL CHECK (length(suite_id)>0),
  version text NOT NULL CHECK (length(version)>0),
  payload jsonb NOT NULL CHECK (jsonb_typeof(payload)='object'
    AND jsonb_typeof(payload->'instance_ids')='array' AND jsonb_array_length(payload->'instance_ids')>0),
  sha256 text NOT NULL CHECK (sha256 ~ '^[0-9a-f]{64}$'),
  created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
  PRIMARY KEY(suite_id,version)
);
CREATE TABLE totem_benchmark_private.dynamic_suite_members (
  suite_id text NOT NULL,
  version text NOT NULL,
  instance_id text NOT NULL REFERENCES totem_benchmark.dynamic_instances(instance_id),
  ordinal integer NOT NULL CHECK (ordinal>=0),
  PRIMARY KEY(suite_id,version,instance_id),
  UNIQUE(suite_id,version,ordinal),
  FOREIGN KEY(suite_id,version) REFERENCES totem_benchmark_private.dynamic_suite_versions(suite_id,version)
);
CREATE INDEX dynamic_suite_members_instance_idx ON totem_benchmark_private.dynamic_suite_members(instance_id);
CREATE TABLE totem_benchmark.dynamic_runs (
  run_id text PRIMARY KEY CHECK (length(run_id)>0),
  instance_id text NOT NULL REFERENCES totem_benchmark.dynamic_instances(instance_id),
  adapter_mode text NOT NULL CHECK (length(adapter_mode)>0),
  run_kind text NOT NULL CHECK (run_kind IN ('framework_verification','real_totem')),
  config jsonb NOT NULL CHECK (jsonb_typeof(config)='object'),
  status text NOT NULL CHECK (status IN ('collecting','finished')),
  trace_count integer NOT NULL CHECK (trace_count>=0),
  payload_sha256 text NOT NULL CHECK (payload_sha256 ~ '^[0-9a-f]{64}$'),
  created_at timestamptz NOT NULL DEFAULT clock_timestamp()
);
CREATE INDEX dynamic_runs_instance_idx ON totem_benchmark.dynamic_runs(instance_id);
CREATE TABLE totem_benchmark_private.dynamic_trace (
  run_id text NOT NULL REFERENCES totem_benchmark.dynamic_runs(run_id),
  seq integer NOT NULL CHECK (seq>=0),
  payload jsonb NOT NULL CHECK (jsonb_typeof(payload)='object'
    AND jsonb_typeof(payload->'seq')='number' AND (payload->>'seq') ~ '^(0|[1-9][0-9]*)$'
    AND (payload->>'seq')::integer=seq AND jsonb_typeof(payload->'payload')='object'),
  payload_sha256 text NOT NULL CHECK (payload_sha256 ~ '^[0-9a-f]{64}$'),
  PRIMARY KEY(run_id,seq)
);
CREATE TABLE totem_benchmark_private.dynamic_run_artifacts (
  run_id text PRIMARY KEY REFERENCES totem_benchmark.dynamic_runs(run_id),
  context jsonb NOT NULL CHECK (jsonb_typeof(context)='object'),
  execution jsonb NOT NULL CHECK (jsonb_typeof(execution)='object' AND NOT execution ? 'trace')
);
CREATE TABLE totem_benchmark_private.dynamic_scores (
  run_id text NOT NULL REFERENCES totem_benchmark.dynamic_runs(run_id),
  evaluator_version text NOT NULL CHECK (length(evaluator_version)>0),
  grade jsonb NOT NULL CHECK (jsonb_typeof(grade)='object'),
  grade_sha256 text NOT NULL CHECK (grade_sha256 ~ '^[0-9a-f]{64}$'),
  created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
  PRIMARY KEY(run_id,evaluator_version)
);

CREATE FUNCTION totem_benchmark_private.dynamic_v1_block_mutation()
RETURNS trigger LANGUAGE plpgsql SECURITY INVOKER SET search_path = '' AS $$
BEGIN
  RAISE EXCEPTION 'frozen dynamic benchmark content is immutable: %.%', TG_TABLE_SCHEMA,TG_TABLE_NAME;
END;
$$;

CREATE FUNCTION totem_benchmark_private.dynamic_v1_run_insert_guard()
RETURNS trigger LANGUAGE plpgsql SECURITY INVOKER SET search_path = '' AS $$
BEGIN
  IF NEW.status <> 'collecting' THEN RAISE EXCEPTION 'a run must begin collecting'; END IF;
  RETURN NEW;
END;
$$;

CREATE FUNCTION totem_benchmark_private.dynamic_v1_trace_guard()
RETURNS trigger LANGUAGE plpgsql SECURITY INVOKER SET search_path = '' AS $$
DECLARE r totem_benchmark.dynamic_runs%ROWTYPE; actual_count integer;
BEGIN
  SELECT * INTO r FROM totem_benchmark.dynamic_runs WHERE run_id=NEW.run_id FOR UPDATE;
  IF NOT FOUND OR r.status <> 'collecting' THEN RAISE EXCEPTION 'run trace is frozen or missing'; END IF;
  SELECT count(*) INTO actual_count FROM totem_benchmark_private.dynamic_trace WHERE run_id=NEW.run_id;
  IF NEW.seq <> actual_count THEN RAISE EXCEPTION 'trace sequence must be contiguous'; END IF;
  IF NEW.seq >= r.trace_count THEN RAISE EXCEPTION 'trace exceeds declared count'; END IF;
  RETURN NEW;
END;
$$;

CREATE FUNCTION totem_benchmark_private.dynamic_v1_suite_member_guard()
RETURNS trigger LANGUAGE plpgsql SECURITY INVOKER SET search_path = '' AS $$
DECLARE declared_id text;
BEGIN
  SELECT payload->'instance_ids'->>NEW.ordinal INTO declared_id
  FROM totem_benchmark_private.dynamic_suite_versions WHERE suite_id=NEW.suite_id AND version=NEW.version;
  IF declared_id IS DISTINCT FROM NEW.instance_id THEN
    RAISE EXCEPTION 'suite membership differs from frozen manifest';
  END IF;
  RETURN NEW;
END;
$$;

CREATE FUNCTION totem_benchmark_private.dynamic_v1_run_update_guard()
RETURNS trigger LANGUAGE plpgsql SECURITY INVOKER SET search_path = '' AS $$
DECLARE actual_count integer;
BEGIN
  IF OLD.status <> 'collecting' OR NEW.status <> 'finished'
    OR (to_jsonb(NEW)-'status') IS DISTINCT FROM (to_jsonb(OLD)-'status') THEN
    RAISE EXCEPTION 'run metadata is immutable';
  END IF;
  SELECT count(*) INTO actual_count FROM totem_benchmark_private.dynamic_trace WHERE run_id=NEW.run_id;
  IF actual_count <> NEW.trace_count THEN RAISE EXCEPTION 'trace is incomplete'; END IF;
  IF NOT EXISTS (SELECT 1 FROM totem_benchmark_private.dynamic_run_artifacts WHERE run_id=NEW.run_id) THEN
    RAISE EXCEPTION 'run artifacts missing';
  END IF;
  IF NOT EXISTS (SELECT 1 FROM totem_benchmark_private.dynamic_scores WHERE run_id=NEW.run_id) THEN
    RAISE EXCEPTION 'run grade missing';
  END IF;
  RETURN NEW;
END;
$$;

CREATE FUNCTION totem_benchmark_private.dynamic_v1_score_guard()
RETURNS trigger LANGUAGE plpgsql SECURITY INVOKER SET search_path = '' AS $$
DECLARE world_doc jsonb; c jsonb; ev jsonb; ref jsonb; seen text[] := '{}'; cs numeric; ts numeric; total numeric;
  expected_count integer;
BEGIN
  SELECT i.world,r.trace_count INTO world_doc,expected_count FROM totem_benchmark.dynamic_runs r
    JOIN totem_benchmark.dynamic_instances i ON i.instance_id=r.instance_id WHERE r.run_id=NEW.run_id;
  IF NOT FOUND THEN RAISE EXCEPTION 'grade run does not exist'; END IF;
  IF (SELECT count(*) FROM totem_benchmark_private.dynamic_trace WHERE run_id=NEW.run_id) <> expected_count
    OR NOT EXISTS(SELECT 1 FROM totem_benchmark_private.dynamic_run_artifacts WHERE run_id=NEW.run_id) THEN
    RAISE EXCEPTION 'grade requires complete trace and artifacts';
  END IF;
  IF NEW.grade->>'evaluator_version' IS DISTINCT FROM NEW.evaluator_version THEN
    RAISE EXCEPTION 'evaluator version does not match grade';
  END IF;
  IF jsonb_typeof(NEW.grade->'checks') IS DISTINCT FROM 'array' OR jsonb_array_length(NEW.grade->'checks')=0 THEN
    RAISE EXCEPTION 'grade requires non-empty checks';
  END IF;
  IF jsonb_typeof(NEW.grade->'context_score') IS DISTINCT FROM 'number'
    OR jsonb_typeof(NEW.grade->'task_score') IS DISTINCT FROM 'number'
    OR jsonb_typeof(NEW.grade->'total_score') IS DISTINCT FROM 'number' THEN
    RAISE EXCEPTION 'grade scores must be numbers';
  END IF;
  cs := (NEW.grade->>'context_score')::numeric;
  ts := (NEW.grade->>'task_score')::numeric;
  total := (NEW.grade->>'total_score')::numeric;
  IF cs<0 OR cs>50 OR ts<0 OR ts>50 OR total<0 OR total>100 OR abs(total-cs-ts)>0.001 THEN
    RAISE EXCEPTION 'grade score totals invalid';
  END IF;
  FOR c IN SELECT value FROM jsonb_array_elements(NEW.grade->'checks') LOOP
    IF jsonb_typeof(c->'id') IS DISTINCT FROM 'string' OR c->>'id'='' OR c->>'id'=ANY(seen)
      OR c->>'layer' NOT IN ('context','task') OR c->>'layer' IS NULL THEN
      RAISE EXCEPTION 'check identifiers or layer invalid';
    END IF;
    seen := array_append(seen,c->>'id');
    ev := c->'evidence';
    IF jsonb_typeof(ev) IS DISTINCT FROM 'object'
      OR jsonb_typeof(ev->'source_ids') IS DISTINCT FROM 'array'
      OR jsonb_typeof(ev->'trace_seqs') IS DISTINCT FROM 'array' THEN
      RAISE EXCEPTION 'evidence requires source_ids and trace_seqs arrays';
    END IF;
    IF EXISTS(SELECT 1 FROM jsonb_object_keys(ev) k WHERE k NOT IN ('source_ids','trace_seqs')) THEN
      RAISE EXCEPTION 'evidence contains a foreign scope';
    END IF;
    FOR ref IN SELECT value FROM jsonb_array_elements(ev->'source_ids') LOOP
      IF jsonb_typeof(ref) IS DISTINCT FROM 'string'
        OR NOT EXISTS(SELECT 1 FROM jsonb_array_elements(world_doc->'records') src WHERE src->>'id'=(ref#>>'{}')) THEN
        RAISE EXCEPTION 'grade source reference is outside this instance';
      END IF;
    END LOOP;
    FOR ref IN SELECT value FROM jsonb_array_elements(ev->'trace_seqs') LOOP
      IF jsonb_typeof(ref) IS DISTINCT FROM 'number' OR ref::text !~ '^(0|[1-9][0-9]*)$' THEN
        RAISE EXCEPTION 'trace evidence reference must be an integer';
      END IF;
      IF NOT EXISTS(SELECT 1 FROM totem_benchmark_private.dynamic_trace t WHERE t.run_id=NEW.run_id AND t.seq=(ref::text)::integer) THEN
        RAISE EXCEPTION 'grade trace reference is outside this run';
      END IF;
    END LOOP;
  END LOOP;
  RETURN NEW;
END;
$$;

CREATE TRIGGER dynamic_runs_insert_guard BEFORE INSERT ON totem_benchmark.dynamic_runs
  FOR EACH ROW EXECUTE FUNCTION totem_benchmark_private.dynamic_v1_run_insert_guard();
CREATE TRIGGER dynamic_trace_insert_guard BEFORE INSERT ON totem_benchmark_private.dynamic_trace
  FOR EACH ROW EXECUTE FUNCTION totem_benchmark_private.dynamic_v1_trace_guard();
CREATE TRIGGER dynamic_suite_member_insert_guard BEFORE INSERT ON totem_benchmark_private.dynamic_suite_members
  FOR EACH ROW EXECUTE FUNCTION totem_benchmark_private.dynamic_v1_suite_member_guard();
CREATE TRIGGER dynamic_runs_update_guard BEFORE UPDATE ON totem_benchmark.dynamic_runs
  FOR EACH ROW EXECUTE FUNCTION totem_benchmark_private.dynamic_v1_run_update_guard();
CREATE TRIGGER dynamic_runs_delete_guard BEFORE DELETE ON totem_benchmark.dynamic_runs
  FOR EACH ROW EXECUTE FUNCTION totem_benchmark_private.dynamic_v1_block_mutation();
CREATE TRIGGER dynamic_scores_insert_guard BEFORE INSERT ON totem_benchmark_private.dynamic_scores
  FOR EACH ROW EXECUTE FUNCTION totem_benchmark_private.dynamic_v1_score_guard();

CREATE TRIGGER dynamic_component_frozen BEFORE UPDATE OR DELETE ON totem_benchmark_private.dynamic_component_versions
  FOR EACH ROW EXECUTE FUNCTION totem_benchmark_private.dynamic_v1_block_mutation();
CREATE TRIGGER dynamic_recipe_frozen BEFORE UPDATE OR DELETE ON totem_benchmark_private.dynamic_recipe_versions
  FOR EACH ROW EXECUTE FUNCTION totem_benchmark_private.dynamic_v1_block_mutation();
CREATE TRIGGER dynamic_instance_frozen BEFORE UPDATE OR DELETE ON totem_benchmark.dynamic_instances
  FOR EACH ROW EXECUTE FUNCTION totem_benchmark_private.dynamic_v1_block_mutation();
CREATE TRIGGER dynamic_instance_artifacts_frozen BEFORE UPDATE OR DELETE ON totem_benchmark_private.dynamic_instance_artifacts
  FOR EACH ROW EXECUTE FUNCTION totem_benchmark_private.dynamic_v1_block_mutation();
CREATE TRIGGER dynamic_suite_frozen BEFORE UPDATE OR DELETE ON totem_benchmark_private.dynamic_suite_versions
  FOR EACH ROW EXECUTE FUNCTION totem_benchmark_private.dynamic_v1_block_mutation();
CREATE TRIGGER dynamic_suite_members_frozen BEFORE UPDATE OR DELETE ON totem_benchmark_private.dynamic_suite_members
  FOR EACH ROW EXECUTE FUNCTION totem_benchmark_private.dynamic_v1_block_mutation();
CREATE TRIGGER dynamic_trace_frozen BEFORE UPDATE OR DELETE ON totem_benchmark_private.dynamic_trace
  FOR EACH ROW EXECUTE FUNCTION totem_benchmark_private.dynamic_v1_block_mutation();
CREATE TRIGGER dynamic_run_artifacts_frozen BEFORE UPDATE OR DELETE ON totem_benchmark_private.dynamic_run_artifacts
  FOR EACH ROW EXECUTE FUNCTION totem_benchmark_private.dynamic_v1_block_mutation();
CREATE TRIGGER dynamic_scores_frozen BEFORE UPDATE OR DELETE ON totem_benchmark_private.dynamic_scores
  FOR EACH ROW EXECUTE FUNCTION totem_benchmark_private.dynamic_v1_block_mutation();

ALTER TABLE totem_benchmark_private.dynamic_component_versions ENABLE ROW LEVEL SECURITY;
ALTER TABLE totem_benchmark_private.dynamic_recipe_versions ENABLE ROW LEVEL SECURITY;
ALTER TABLE totem_benchmark.dynamic_instances ENABLE ROW LEVEL SECURITY;
ALTER TABLE totem_benchmark_private.dynamic_instance_artifacts ENABLE ROW LEVEL SECURITY;
ALTER TABLE totem_benchmark_private.dynamic_suite_versions ENABLE ROW LEVEL SECURITY;
ALTER TABLE totem_benchmark_private.dynamic_suite_members ENABLE ROW LEVEL SECURITY;
ALTER TABLE totem_benchmark.dynamic_runs ENABLE ROW LEVEL SECURITY;
ALTER TABLE totem_benchmark_private.dynamic_trace ENABLE ROW LEVEL SECURITY;
ALTER TABLE totem_benchmark_private.dynamic_run_artifacts ENABLE ROW LEVEL SECURITY;
ALTER TABLE totem_benchmark_private.dynamic_scores ENABLE ROW LEVEL SECURITY;

REVOKE ALL ON TABLE
  totem_benchmark_private.dynamic_component_versions,
  totem_benchmark_private.dynamic_recipe_versions,
  totem_benchmark.dynamic_instances,
  totem_benchmark_private.dynamic_instance_artifacts,
  totem_benchmark_private.dynamic_suite_versions,
  totem_benchmark_private.dynamic_suite_members,
  totem_benchmark.dynamic_runs,
  totem_benchmark_private.dynamic_trace,
  totem_benchmark_private.dynamic_run_artifacts,
  totem_benchmark_private.dynamic_scores
FROM PUBLIC, anon, authenticated, service_role;

GRANT SELECT,INSERT ON TABLE
  totem_benchmark_private.dynamic_component_versions,
  totem_benchmark_private.dynamic_recipe_versions,
  totem_benchmark.dynamic_instances,
  totem_benchmark_private.dynamic_instance_artifacts,
  totem_benchmark_private.dynamic_suite_versions,
  totem_benchmark_private.dynamic_suite_members,
  totem_benchmark.dynamic_runs,
  totem_benchmark_private.dynamic_trace,
  totem_benchmark_private.dynamic_run_artifacts,
  totem_benchmark_private.dynamic_scores
TO service_role;
GRANT UPDATE(status) ON totem_benchmark.dynamic_runs TO service_role;

REVOKE ALL ON FUNCTION totem_benchmark_private.dynamic_v1_block_mutation(),
  totem_benchmark_private.dynamic_v1_run_insert_guard(),
  totem_benchmark_private.dynamic_v1_trace_guard(),
  totem_benchmark_private.dynamic_v1_suite_member_guard(),
  totem_benchmark_private.dynamic_v1_run_update_guard(),
  totem_benchmark_private.dynamic_v1_score_guard()
FROM PUBLIC, anon, authenticated;
GRANT EXECUTE ON FUNCTION totem_benchmark_private.dynamic_v1_block_mutation(),
  totem_benchmark_private.dynamic_v1_run_insert_guard(),
  totem_benchmark_private.dynamic_v1_trace_guard(),
  totem_benchmark_private.dynamic_v1_suite_member_guard(),
  totem_benchmark_private.dynamic_v1_run_update_guard(),
  totem_benchmark_private.dynamic_v1_score_guard()
TO service_role;


-- Totem dynamic persistence v1.0 -> v1.1, additive migration only.
-- Apply once after the v1.0 schema. New installations use dynamic_schema.sql,
-- which already includes these objects; do not apply this migration twice.
-- No existing instance, run, score, or legacy table is rewritten.

CREATE TABLE totem_benchmark.dynamic_attempts (
  attempt_id text PRIMARY KEY CHECK(length(attempt_id)>0),
  instance_id text NOT NULL REFERENCES totem_benchmark.dynamic_instances(instance_id),
  adapter_mode text NOT NULL CHECK(length(adapter_mode)>0),
  run_kind text NOT NULL CHECK(run_kind IN ('framework_verification','real_totem')),
  config jsonb NOT NULL CHECK(jsonb_typeof(config)='object'),
  payload_sha256 text NOT NULL CHECK(payload_sha256 ~ '^[0-9a-f]{64}$'),
  created_at timestamptz NOT NULL DEFAULT clock_timestamp()
);
CREATE INDEX dynamic_attempts_instance_idx ON totem_benchmark.dynamic_attempts(instance_id);
CREATE TABLE totem_benchmark_private.dynamic_attempt_outcomes (
  attempt_id text PRIMARY KEY REFERENCES totem_benchmark.dynamic_attempts(attempt_id),
  status text NOT NULL CHECK(status IN ('finished','invalid_output','adapter_error','adapter_timeout','runner_error')),
  run_id text UNIQUE REFERENCES totem_benchmark.dynamic_runs(run_id),
  error jsonb CHECK(error IS NULL OR (jsonb_typeof(error)='object' AND error<>'{}'::jsonb)),
  payload_sha256 text NOT NULL CHECK(payload_sha256 ~ '^[0-9a-f]{64}$'),
  finished_at timestamptz NOT NULL DEFAULT clock_timestamp(),
  CHECK((status='finished' AND run_id IS NOT NULL AND error IS NULL)
     OR (status<>'finished' AND run_id IS NULL AND error IS NOT NULL))
);

CREATE FUNCTION totem_benchmark_private.dynamic_v11_execution_binding_guard()
RETURNS trigger LANGUAGE plpgsql SECURITY INVOKER SET search_path = '' AS $$
DECLARE evaluation jsonb;
BEGIN
  IF (NEW.config ? 'suite_id') IS DISTINCT FROM (NEW.config ? 'suite_version') THEN
    RAISE EXCEPTION 'suite_id and suite_version must be supplied together';
  END IF;
  IF NEW.config ? 'suite_id' THEN
    IF jsonb_typeof(NEW.config->'suite_id') IS DISTINCT FROM 'string'
      OR jsonb_typeof(NEW.config->'suite_version') IS DISTINCT FROM 'string'
      OR length(NEW.config->>'suite_id')=0 OR length(NEW.config->>'suite_version')=0
      OR NOT EXISTS(SELECT 1 FROM totem_benchmark_private.dynamic_suite_members m
         WHERE m.suite_id=NEW.config->>'suite_id' AND m.version=NEW.config->>'suite_version'
           AND m.instance_id=NEW.instance_id) THEN
      RAISE EXCEPTION 'invalid explicit suite execution binding';
    END IF;
    SELECT s.payload->'evaluation' INTO evaluation FROM totem_benchmark_private.dynamic_suite_versions s
      WHERE s.suite_id=NEW.config->>'suite_id' AND s.version=NEW.config->>'suite_version';
    IF evaluation IS NOT NULL AND (
      jsonb_typeof(evaluation) IS DISTINCT FROM 'object'
      OR jsonb_typeof(evaluation->'evaluator_version') IS DISTINCT FROM 'string'
      OR jsonb_typeof(evaluation->'score_profile') IS DISTINCT FROM 'string'
      OR jsonb_typeof(evaluation->'controller') IS DISTINCT FROM 'string'
      OR length(evaluation->>'evaluator_version')=0 OR length(evaluation->>'score_profile')=0 OR length(evaluation->>'controller')=0
      OR NEW.config->'evaluator_version' IS DISTINCT FROM evaluation->'evaluator_version'
      OR NEW.config->'score_profile' IS DISTINCT FROM evaluation->'score_profile'
      OR NEW.config->'controller' IS DISTINCT FROM evaluation->'controller') THEN
      RAISE EXCEPTION 'execution config violates the frozen suite evaluation policy';
    END IF;
  END IF;
  IF NEW.config ? 'run_group_id' AND (jsonb_typeof(NEW.config->'run_group_id') IS DISTINCT FROM 'string'
      OR length(NEW.config->>'run_group_id')=0) THEN
    RAISE EXCEPTION 'run_group_id must be a non-empty string';
  END IF;
  RETURN NEW;
END;
$$;

CREATE FUNCTION totem_benchmark_private.dynamic_v11_initial_grade_policy_guard()
RETURNS trigger LANGUAGE plpgsql SECURITY INVOKER SET search_path = '' AS $$
DECLARE declared jsonb;
BEGIN
  IF NOT EXISTS(SELECT 1 FROM totem_benchmark_private.dynamic_scores WHERE run_id=NEW.run_id) THEN
    SELECT config INTO declared FROM totem_benchmark.dynamic_runs WHERE run_id=NEW.run_id;
    IF ((declared ? 'evaluator_version') AND NEW.evaluator_version IS DISTINCT FROM declared->>'evaluator_version')
      OR ((declared ? 'score_profile') AND NEW.grade->'score_profile' IS DISTINCT FROM declared->'score_profile') THEN
      RAISE EXCEPTION 'initial grade violates the frozen evaluation policy';
    END IF;
  END IF;
  RETURN NEW;
END;
$$;

CREATE FUNCTION totem_benchmark_private.dynamic_v11_attempt_outcome_guard()
RETURNS trigger LANGUAGE plpgsql SECURITY INVOKER SET search_path = '' AS $$
BEGIN
  IF NEW.status='finished' AND NOT EXISTS(
    SELECT 1 FROM totem_benchmark.dynamic_attempts a
      JOIN totem_benchmark.dynamic_runs r ON r.run_id=NEW.run_id
    WHERE a.attempt_id=NEW.attempt_id AND r.status='finished'
      AND a.instance_id=r.instance_id AND a.adapter_mode=r.adapter_mode
      AND a.run_kind=r.run_kind AND a.config=r.config) THEN
    RAISE EXCEPTION 'attempt result does not match its finished run';
  END IF;
  RETURN NEW;
END;
$$;

CREATE TRIGGER dynamic_attempts_binding_guard BEFORE INSERT ON totem_benchmark.dynamic_attempts
  FOR EACH ROW EXECUTE FUNCTION totem_benchmark_private.dynamic_v11_execution_binding_guard();
CREATE TRIGGER dynamic_runs_binding_guard BEFORE INSERT ON totem_benchmark.dynamic_runs
  FOR EACH ROW EXECUTE FUNCTION totem_benchmark_private.dynamic_v11_execution_binding_guard();
CREATE TRIGGER dynamic_initial_grade_policy_guard BEFORE INSERT ON totem_benchmark_private.dynamic_scores
  FOR EACH ROW EXECUTE FUNCTION totem_benchmark_private.dynamic_v11_initial_grade_policy_guard();
CREATE TRIGGER dynamic_attempt_outcomes_guard BEFORE INSERT ON totem_benchmark_private.dynamic_attempt_outcomes
  FOR EACH ROW EXECUTE FUNCTION totem_benchmark_private.dynamic_v11_attempt_outcome_guard();
CREATE TRIGGER dynamic_attempts_frozen BEFORE UPDATE OR DELETE ON totem_benchmark.dynamic_attempts
  FOR EACH ROW EXECUTE FUNCTION totem_benchmark_private.dynamic_v1_block_mutation();
CREATE TRIGGER dynamic_attempt_outcomes_frozen BEFORE UPDATE OR DELETE ON totem_benchmark_private.dynamic_attempt_outcomes
  FOR EACH ROW EXECUTE FUNCTION totem_benchmark_private.dynamic_v1_block_mutation();

ALTER TABLE totem_benchmark.dynamic_attempts ENABLE ROW LEVEL SECURITY;
ALTER TABLE totem_benchmark_private.dynamic_attempt_outcomes ENABLE ROW LEVEL SECURITY;
REVOKE ALL ON TABLE totem_benchmark.dynamic_attempts, totem_benchmark_private.dynamic_attempt_outcomes
  FROM PUBLIC, anon, authenticated, service_role;
GRANT SELECT,INSERT ON TABLE totem_benchmark.dynamic_attempts, totem_benchmark_private.dynamic_attempt_outcomes
  TO service_role;
REVOKE ALL ON FUNCTION totem_benchmark_private.dynamic_v11_execution_binding_guard(),
  totem_benchmark_private.dynamic_v11_attempt_outcome_guard(),
  totem_benchmark_private.dynamic_v11_initial_grade_policy_guard() FROM PUBLIC, anon, authenticated;
GRANT EXECUTE ON FUNCTION totem_benchmark_private.dynamic_v11_execution_binding_guard(),
  totem_benchmark_private.dynamic_v11_attempt_outcome_guard(),
  totem_benchmark_private.dynamic_v11_initial_grade_policy_guard() TO service_role;
