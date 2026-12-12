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
