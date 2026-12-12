#!/usr/bin/env node
'use strict';

/**
 * Regression characterization of the original public Context Lab bundle.
 * A passing probe means the original defect is reproducible. It says nothing
 * about a v2 release. Any input other than the reviewed Git blob is refused.
 */
const assert = require('node:assert/strict');
const { createHash } = require('node:crypto');
const { readFileSync } = require('node:fs');
const vm = require('node:vm');

const commit = '22998af4c1a2ba11a9c1023db50686a0519b9e35';
const source = readFileSync(process.argv[2] ?? 'demos/context-lab/dist/engine.js');
const blob = createHash('sha1').update('blob ' + source.length + '\0').update(source).digest('hex');
assert.equal(blob, 'ffff5dffa81163f11ecab7bf3a6795e1fb8c75fd', 'Unexpected Context Lab source');

// Install just one temporary seam before the legacy IIFE finishes. Each trial
// gets a fresh global and a new copy of the fixture objects. No disk writes.
const anchor = 'root.BenchmarkLab=API;';
const chunks = source.toString('utf8').split(anchor);
assert.equal(chunks.length, 2, 'The probe requires one public API binding');
const hook = `
  root.labTools = {
    worlds: PUBLIC,
    dinner,
    addLocation(known) {
      const id = 'extra_location_notice';
      const record = observation(dinner, id, '09:22', 'group', 3, 'organizer',
        '组织者更正了地点，现为 C 餐厅。', {location:'C 餐厅'});
      const next = dinner.observations.findIndex(item => item.available_at > record.available_at);
      if (next < 1) throw Error('Unexpected dinner itinerary');
      dinner.observations.splice(next, 0, record);
      if (known) ANNOTATIONS[id] = ['update', true];
      return id;
    },
    intercept(handler) {
      const original = generateCandidates;
      generateCandidates = (world, signals) => handler(world, signals, original);
    }
  };
`;
const reviewed = new vm.Script(chunks[0] + anchor + hook + chunks[1], {filename:'context-lab-instrumented.js'});

function fresh() {
  const space = vm.createContext({}, {codeGeneration:{strings:false, wasm:false}});
  reviewed.runInContext(space, {timeout:2000});
  return {lab:space.BenchmarkLab, tools:space.labTools};
}

function full(configure = () => {}) {
  const {lab,tools} = fresh();
  configure(tools);
  return structuredClone(lab.runAll().runs);
}

const allItems = runs => runs.flatMap(run => run.candidates);
const published = runs => allItems(runs).filter(candidate => candidate.status === 'published');
const rows = runs => runs.flatMap(run => run.checkpoints);
const count = (list, mode) => list.filter(row => row.scores[mode].strictPassed).length;
function totals(runs) {
  return {published:published(runs).length, executed:rows(runs).length,
          verified:count(rows(runs),'verified'), arrival:count(rows(runs),'baseline')};
}
function decisions(runs) {
  return rows(runs).map(({id,question,time,reference,scores}) => ({id,question,time,reference,scores}));
}

const original = full();
const control = totals(original);
assert.equal(original.length, 4);
assert.equal(control.executed, 25);
assert.equal(control.published, control.executed);
const blank = full(({worlds}) => {
  for (const world of worlds) {
    for (const item of world.observations) item.raw_content = '';
  }
});
assert.deepEqual(decisions(blank), decisions(original));
assert.deepEqual(allItems(blank),allItems(original));
const noRaw = {...totals(blank), sameTaskReferenceDecision:true};

// Disconnect only the detector-to-generator edge. Check the detector is
// still active and not a single trigger reaches the generated item array.
let emissions = 0;
const cut = full(({intercept}) => intercept((world,signals,generate) => {
  emissions += signals.records.length;
  return generate(world, {...signals, records:[]});
}));
assert.ok(emissions > 0);
assert.ok(published(original).some(item => item.trigger_ids.length > 0));
assert.ok(allItems(cut).every(item => item.trigger_ids.length === 0));
assert.deepEqual(decisions(cut),decisions(original));
assert.deepEqual(totals(cut),control);
const empty = full(({intercept}) => intercept(() => []));
assert.equal(allItems(empty).length,0);
assert.deepEqual(decisions(empty),decisions(original));

const unlabelled = fresh();
unlabelled.tools.addLocation(false);
let unlabelledNewObservation;
try {
  unlabelled.lab.runScenario('dinner');
} catch (error) {
  if (error.name !== 'TypeError') throw error;
  unlabelledNewObservation = {type:error.name,message:error.message};
}
assert.ok(unlabelledNewObservation,'Missing labels should expose the historical error');

const labelled = fresh();
const correction = labelled.tools.addLocation(true);
const dinnerRun = structuredClone(labelled.lab.runScenario('dinner'));
const emitted = dinnerRun.detection.records.find(record => record.observation_id === correction);
assert.ok(emitted && emitted.predictedChange);
const select = (context,field) => context.facts.find(fact => fact.field === field);
const lastThreeActualReferencePass = dinnerRun.checkpoints.slice(-3).map(row => {
  const answer = row.outputs.verified;
  const location = select(answer,'location');
  assert.deepEqual(location.evidence_ids,[correction]);
  assert.deepEqual(select(answer,'start_time'),select(row.reference,'start_time'));
  assert.equal(location.value,'C 餐厅');
  assert.equal(select(row.reference,'location').value,'B 餐厅');
  assert.equal(row.scores.verified.strictPassed,false);
  return [row.id,location.value,select(row.reference,'location').value,row.scores.verified.strictPassed];
});
const labelledCorrection = {
  published:published([dinnerRun]).length, executed:dinnerRun.checkpoints.length,
  passed:count(dinnerRun.checkpoints,'verified'), lastThreeActualReferencePass,
};
assert.equal(labelledCorrection.executed,6);
assert.equal(labelledCorrection.passed,3);

// Add a source identifier to the question. Find the failing subcheck by
// its observed flag rather than by positional indexing into the validator.
const hinted = fresh();
const dinner = hinted.tools.dinner;
dinner.question += ' 请特别核对 ' + dinner.observations.find(event => event.authenticated_role==='organizer').event_id;
const attempted = hinted.lab.runScenario(dinner.id).candidates;
const failures = attempted.filter(candidate => candidate.status==='published' &&
  candidate.validation.checks.some(check => !check.passed));
const disclosedHint = {publishedWithFailedCheck:failures.length, inspected:attempted.length};
assert.equal(failures.length,dinner.schedule.length);

const result = {
  scope:'Synthetic legacy bundle only. Controlled variants in memory. No product, framework integration or production tests.',
  commit,blob,node:process.version,control,noRaw,noDetectorFeed:totals(cut),
  bypassCandidateList:totals(empty),unlabelledNewObservation,labelledCorrection,disclosedHint,
};
process.stdout.write(JSON.stringify(result,null,2)+'\n');
