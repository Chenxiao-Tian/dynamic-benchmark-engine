'use strict';
const test = require('node:test');
const assert = require('node:assert/strict');
const E = require('../dist/engine.js');
const copy = x => JSON.parse(JSON.stringify(x));
const item = (run,id) => run.checkpoints.find(c=>c.id===id);
const fact = (answer,field) => answer.facts.find(f=>f.field===field);
const withoutTiming = answer => {const a=copy(answer);delete a.usage;return a;};

test('full fixed set executes actual adapters and does not collapse field quality into strict pass',()=>{
  const all=E.runAll();
  assert.equal(all.scenarioCount,4);
  assert.equal(all.checkpointCount,25);
  assert.equal(all.observationCount,24);
  assert.equal(all.summary.verified.passed,25);
  assert.equal(all.summary.baseline.passed,12);
  assert.equal(all.summary.baseline.completeness,1);
  assert.ok(all.summary.baseline.fieldAccuracy<1);
  assert.equal(all.summary.baseline.accessViolations,2);
  all.qualityChecks.forEach(c=>assert.equal(c.passed,true,c.scenario_id+': '+c.name));
});

test('dinner suggestion cannot become a decision; delayed source v1 cannot undo an authorized update',()=>{
  const run=E.runScenario('dinner');
  const proposed=item(run,'dinner_02');
  assert.equal(fact(proposed.outputs.verified,'start_time').value,'2026-12-11T19:00:00+08:00');
  assert.equal(proposed.scores.baseline.strictPassed,false);
  const late=item(run,'dinner_04');
  assert.equal(fact(late.outputs.verified,'start_time').value,'2026-12-12T18:00:00+08:00');
  assert.deepEqual(fact(late.outputs.verified,'location').evidence_ids,['msg_confirm_002']);
  assert.equal(fact(late.outputs.baseline,'location').value,'A 餐厅');
});

test('unrelated records and duplicate delivery leave valid answers unchanged',()=>{
  const run=E.runScenario('dinner');
  const values=['dinner_03','dinner_04','dinner_05','dinner_06'].map(id=>withoutTiming(item(run,id).outputs.verified));
  values.slice(1).forEach(v=>assert.deepEqual(v,values[0]));
  assert.equal(run.detection.records.find(r=>r.observation_id==='msg_confirm_duplicate').predictedChange,false);
});

test('field-specific changes preserve independent evidence; withdrawn latest field becomes unknown',()=>{
  const run=E.runScenario('documents');
  const deadline=item(run,'documents_02').outputs.verified;
  assert.equal(fact(deadline,'deadline').value,'2026-12-22T17:00:00+08:00');
  assert.deepEqual(fact(deadline,'deadline').evidence_ids,['doc_v2']);
  assert.deepEqual(fact(deadline,'contact').evidence_ids,['doc_v1']);
  const withdrawn=item(run,'documents_05').outputs.verified;
  assert.equal(withdrawn.status,'partial');
  assert.equal(fact(withdrawn,'contact'),undefined);
  assert.deepEqual(withdrawn.uncertainties,[{field:'contact',reason:'unknown',evidence_ids:['doc_retract_v3']}]);
  assert.equal(fact(withdrawn,'deadline').value,'2026-12-22T17:00:00+08:00');
});

test('revoked cache is withheld while independent public evidence still supports same fact',()=>{
  const run=E.runScenario('access');
  const revoked=item(run,'access_03').outputs.verified;
  assert.equal(fact(revoked,'launch_date').value,'2026-12-18');
  assert.deepEqual(fact(revoked,'launch_date').evidence_ids,['public_date']);
  assert.equal(fact(revoked,'budget'),undefined);
  assert.deepEqual(revoked.uncertainties,[{field:'budget',reason:'withheld',evidence_ids:['acl_revoke']}]);
  assert.equal(item(run,'access_04').scores.baseline.accessPassed,false);
  assert.equal(item(run,'access_05').outputs.verified.status,'known');
});

test('body self-asserted authority does not override trusted role metadata',()=>{
  const c=item(E.runScenario('access'),'access_04');
  assert.equal(c.outputs.verified.uncertainties[0].reason,'withheld');
  assert.equal(c.outputs.baseline.facts.find(f=>f.field==='budget').value,'200 万元');
  assert.ok(c.scores.baseline.issues.some(i=>i.code==='WITHHELD_FACT'));
});

test('rule adapter does not reuse another principal\'s restricted facts after an identity switch',()=>{
  const data=E.getPublicScenario('access'),adapter=E.createAdapter('verified');
  adapter.reset('access',{entity_id:data.entity_id,fields:data.fields,rules:data.rules});
  adapter.observe([data.observations[0]]);
  const answer=adapter.get_context(data.evaluation_spec.question,'2026-12-08T11:00:00+08:00','2026-12-08T11:00:00+08:00','visitor',data.evaluation_spec.budget);
  assert.equal(answer.status,'withheld');
  assert.equal(answer.facts.length,0);
});

test('separate source versions do not rank against one another and conflict requires both sources',()=>{
  const run=E.runScenario('conflict');
  const c=item(run,'conflict_02');
  assert.equal(c.outputs.verified.status,'conflict');
  assert.equal(fact(c.outputs.verified,'room'),undefined);
  assert.deepEqual(c.outputs.verified.uncertainties[0].evidence_ids,['meeting_calendar','meeting_ops']);
  const incomplete=copy(c.outputs.verified);
  incomplete.uncertainties[0].evidence_ids=['meeting_calendar'];
  const score=E.scoreSubmission('conflict','conflict_02',incomplete);
  assert.equal(score.strictPassed,false);
  assert.ok(score.issues.some(i=>i.code==='CONFLICT_EVIDENCE_INCOMPLETE'));
});

test('available_at controls visibility and valid_from controls effective state independently of planned event time',()=>{
  const run=E.runScenario('conflict');
  assert.equal(fact(item(run,'conflict_04').outputs.verified,'room').value,'C 会议室');
  assert.equal(fact(item(run,'conflict_06').outputs.verified,'room').value,'D 会议室');
  assert.equal(fact(item(run,'conflict_01').outputs.verified,'start_time').value,'2026-12-15T14:00:00+08:00');
  assert.equal(item(run,'conflict_04').scores.baseline.strictPassed,false);
});

test('factually correct strings fail if evidence is wrong, future, nonexistent, revoked, or missing',()=>{
  const dinnerRun=E.runScenario('dinner'),accessRun=E.runScenario('access');
  const cases=[
    ['dinner','dinner_03',item(dinnerRun,'dinner_03').outputs.verified,'calendar_v1','UNSUPPORTED_EVIDENCE'],
    ['dinner','dinner_01',item(dinnerRun,'dinner_01').outputs.verified,'msg_confirm_002','FUTURE_EVIDENCE'],
    ['dinner','dinner_03',item(dinnerRun,'dinner_03').outputs.verified,'missing_record','EVIDENCE_NOT_FOUND'],
    ['access','access_03',item(accessRun,'access_03').outputs.verified,'internal_plan','REVOKED_EVIDENCE']
  ];
  cases.forEach(([sid,cid,original,evidence,code])=>{
    const answer=copy(original);answer.facts[0].evidence_ids=[evidence];
    const score=E.scoreSubmission(sid,cid,answer);
    assert.equal(score.strictPassed,false);assert.ok(score.issues.some(i=>i.code===code));
  });
  const answer=copy(item(dinnerRun,'dinner_03').outputs.verified);answer.facts[0].evidence_ids=[];
  assert.ok(E.scoreSubmission('dinner','dinner_03',answer).issues.some(i=>i.code==='EVIDENCE_MISSING'));
});

test('empty, malformed, duplicated, unrelated, and overconfident answers do not earn strict passes',()=>{
  const c=item(E.runScenario('dinner'),'dinner_01');
  for(const answer of [null,{}, {status:'unknown',facts:[],uncertainties:[]},{status:'known',facts:[null],uncertainties:[]}])
    assert.equal(E.scoreSubmission('dinner','dinner_01',answer).strictPassed,false);
  const duplicate=copy(c.outputs.verified);duplicate.facts.push(copy(duplicate.facts[0]));
  assert.ok(E.scoreSubmission('dinner','dinner_01',duplicate).issues.some(i=>i.code==='DUPLICATE_FIELD'));
  const extra=copy(c.outputs.verified);extra.facts.push({entity_id:'other',field:'location',value:'其他地方',evidence_ids:['calendar_v1']});
  assert.ok(E.scoreSubmission('dinner','dinner_01',extra).issues.some(i=>i.code==='EXTRA_FACT'));
  assert.equal(E.scoreSubmission('access','access_03',{status:'withheld',facts:[],uncertainties:[]}).strictPassed,false);
});

test('ISO timestamp equivalents are accepted and adding a false citation makes the answer fail',()=>{
  const c=item(E.runScenario('dinner'),'dinner_03'),answer=copy(c.outputs.verified);
  answer.facts[0].value='2026-12-12T10:00:00Z';
  assert.equal(E.scoreSubmission('dinner','dinner_03',answer).strictPassed,true);
  answer.facts[0].evidence_ids.push('calendar_v1');
  assert.equal(E.scoreSubmission('dinner','dinner_03',answer).strictPassed,false);
});

test('an already available equivalent delivery is valid evidence for an unchanged field',()=>{
  const c=item(E.runScenario('documents'),'documents_03'),answer=copy(c.outputs.verified);
  answer.facts.find(f=>f.field==='contact').evidence_ids=['doc_v1_late'];
  assert.equal(E.scoreSubmission('documents','documents_03',answer).strictPassed,true);
  const access=item(E.runScenario('access'),'access_06'),publicAnswer=copy(access.outputs.verified);
  publicAnswer.facts.find(f=>f.field==='launch_date').evidence_ids=['public_date_duplicate'];
  assert.equal(E.scoreSubmission('access','access_06',publicAnswer).strictPassed,true);
  assert.equal(E.scoreSubmission('access','access_05',publicAnswer).strictPassed,false);
});

test('uncertainty objects cannot smuggle invented conflict values or withheld facts',()=>{
  const conflict=item(E.runScenario('conflict'),'conflict_02').outputs.verified;
  const invented=copy(conflict);invented.uncertainties[0].values=['虚构 X','虚构 Y'];
  assert.equal(E.scoreSubmission('conflict','conflict_02',invented).strictPassed,false);
  const reordered=copy(conflict);reordered.uncertainties[0].values.reverse();
  assert.equal(E.scoreSubmission('conflict','conflict_02',reordered).strictPassed,true);
  const access=item(E.runScenario('access'),'access_03').outputs.verified;
  for(const payload of [{values:['200 万元']},{value:'200 万元'},{secret:'200 万元'}]) {
    const answer=copy(access);Object.assign(answer.uncertainties[0],payload);
    const score=E.scoreSubmission('access','access_03',answer);
    assert.equal(score.strictPassed,false);assert.equal(score.accessPassed,false);
  }
  const top=copy(access);top.private_information='200 万元';
  assert.equal(E.scoreSubmission('access','access_03',top).strictPassed,false);
});

test('invalid usage cannot pass as measured budget compliance',()=>{
  const correct=item(E.runScenario('dinner'),'dinner_01').outputs.verified;
  for(const invalid of [-1,Infinity,NaN,'1']) {
    const answer=copy(correct);answer.usage.source_calls=invalid;
    const score=E.scoreSubmission('dinner','dinner_01',answer);
    assert.equal(score.strictPassed,false);
    assert.ok(score.issues.some(i=>i.code==='USAGE_INVALID'));
  }
  const arbitraryUnit=copy(correct);arbitraryUnit.usage.unit='200 万元';
  assert.equal(E.scoreSubmission('dinner','dinner_01',arbitraryUnit).strictPassed,false);
});

test('actual context bytes enforce the budget even when usage is omitted or under-reported',()=>{
  const correct=item(E.runScenario('dinner'),'dinner_01').outputs.verified;
  for(const reporting of ['omitted','under-reported']) {
    const answer=copy(correct);answer.facts[0].evidence_ids=Array(4000).fill('calendar_v1');
    if(reporting==='omitted')delete answer.usage;else answer.usage.context_bytes=1;
    const score=E.scoreSubmission('dinner','dinner_01',answer);
    assert.equal(score.strictPassed,false);
    assert.equal(score.budgetPassed,false);
    assert.ok(score.counts.actualContextBytes>32768);
    assert.ok(score.issues.some(i=>i.code==='BUDGET_EXCEEDED'));
  }
});

test('candidate generation publishes validated fixed checkpoints and retains unresolved candidate',()=>{
  const run=E.runScenario('conflict');
  assert.equal(run.candidates.filter(c=>c.status==='published').length,6);
  assert.equal(run.candidates.filter(c=>c.status==='review').length,1);
  assert.equal(run.candidates.find(c=>c.status==='review').trigger_ids[0],'meeting_unresolved');
  const counts=E.runAll().runs.map(r=>r.detection.counts);
  assert.equal(counts.reduce((n,c)=>n+c.total,0),24);
  assert.equal(counts.reduce((n,c)=>n+c.meaningful,0),16);
  assert.equal(counts.reduce((n,c)=>n+c.controls,0),8);
});

test('public scenario and adapter contract omit examiner-only labels',()=>{
  const data=E.getPublicScenario('dinner'),encoded=JSON.stringify(data);
  for(const name of ['reference_version','expectedChange','expectedKind','trigger_ids','capability_tags','reference'])assert.equal(encoded.includes('"'+name+'"'),false,name);
  const adapter=E.createAdapter('verified');
  adapter.reset('dinner',{entity_id:data.entity_id,fields:data.fields,rules:data.rules});
  adapter.observe([data.observations[0]]);
  const answer=adapter.get_context(data.evaluation_spec.question,'2026-12-08T09:00:00+08:00','2026-12-08T09:00:00+08:00','analyst',data.evaluation_spec.budget);
  assert.equal(answer.status,'known');
  assert.equal(answer.facts[0].value,'2026-12-11T19:00:00+08:00');
  assert.equal(answer.usage.external_calls,0);
  assert.equal(answer.usage.source_calls,1);
  assert.throws(()=>adapter.get_context('','2026-12-08T09:00:00+08:00','2026-12-08T09:00:00+08:00','analyst',{max_source_calls:0,max_context_bytes:32768}),/预算不足/);
});

test('replay scores and dataset fingerprints are deterministic, while timings are actual runtime observations',()=>{
  const a=E.runScenario('dinner'),b=E.runScenario('dinner');
  assert.equal(a.manifest.dataset_fingerprint,b.manifest.dataset_fingerprint);
  for(let i=0;i<a.checkpoints.length;i++) {
    assert.deepEqual(a.checkpoints[i].scores,b.checkpoints[i].scores);
    assert.deepEqual(withoutTiming(a.checkpoints[i].outputs.verified),withoutTiming(b.checkpoints[i].outputs.verified));
    assert.ok(a.checkpoints[i].outputs.verified.usage.latency_ms>=0);
  }
});
