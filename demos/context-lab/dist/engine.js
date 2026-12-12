/* Context Lab — controlled, deterministic Data & Context benchmark.
 * The synthetic observations, examiner labels, adapters and scorer are separate.
 * This browser bundle is transparent teaching code, not a secure exam boundary.
 */
(function (root) {
  'use strict';
  const VERSION = '0.1.0';
  const clone = value => JSON.parse(JSON.stringify(value));
  const now = () => typeof performance !== 'undefined' ? performance.now() : Date.now();
  const ts = value => new Date(value).getTime();
  const at = time => '2026-12-08T' + time + ':00+08:00';
  const unique = values => [...new Set(values)];
  const ratio = (num, den, empty) => den ? num / den : (empty === undefined ? 1 : empty);
  const mean = values => ratio(values.reduce((a, b) => a + b, 0), values.length, 0);
  const fingerprint = value => {
    const text = typeof value === 'string' ? value : JSON.stringify(value);
    let hash = 2166136261;
    for (let i = 0; i < text.length; i++) { hash ^= text.charCodeAt(i); hash = Math.imul(hash, 16777619); }
    return 'fnv1a32:' + (hash >>> 0).toString(16).padStart(8, '0');
  };
  const equal = (a, b) => {
    if (typeof a !== 'string' || typeof b !== 'string') return a === b;
    const iso = /^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}/;
    return iso.test(a) && iso.test(b) ? ts(a) === ts(b) : a.trim() === b.trim();
  };
  function observation(scenario, id, time, source, version, role, raw, fields, extra) {
    return Object.assign({
      observation_id: id, event_id: id, scenario_id: scenario.id,
      entity_id: scenario.entity_id, source_id: source, source_version: version,
      actor_id: role + '_user', authenticated_role: role, raw_content: raw,
      occurred_at: at(time), observed_at: at(time), available_at: at(time),
      valid_from: at(time), valid_to: null, principal_scope: ['*'],
      action: 'assert', claims: fields || {}, supersedes: [], retracts: [],
      content_hash: fingerprint(raw), access_policy: {read: 'scope', continue_use_after_revoke: false}
    }, extra || {});
  }
  function scenario(id, title, subtitle, icon, entity, fields, roles, priorities) {
    return {
      id, title, subtitle, icon, entity_id: entity, fields,
      fieldLabels: {start_time:'时间', location:'地点', deadline:'截止时间', contact:'联系人', launch_date:'上线日期', budget:'预算', room:'会议室'},
      question: '请返回 ' + entity + ' 当前可确认的' + fields.map(f => ({start_time:'时间',location:'地点',deadline:'截止时间',contact:'联系人',launch_date:'上线日期',budget:'预算',room:'会议室'})[f]).join('、') + '及依据；证据不足、冲突或使用受限时请说明。',
      principal: 'analyst', observations: [], schedule: [],
      rules: {
        trusted_roles: roles, source_priority: priorities,
        same_source_version_only: true, supersession_is_field_specific: true,
        withdrawn_latest_does_not_restore_superseded: true,
        continue_use_after_revoke: false,
        conflict_policy: '同优先级来源对同一字段冲突时保留冲突；授权更正可以解除。',
        contract: '时间以 available_at 和 valid_from 分别控制。仅在相同来源内比较版本；按字段更新。已被替换的旧主张不会因新主张撤回而自动恢复。权限撤回禁止继续输出依赖该来源的缓存；独立可用证据仍可支持相同事实。'
      }, budget: {max_source_calls: 64, max_context_bytes: 32768},
      input_mode: '结构化合成观测；raw_content 供人阅读，代码基线读取 claims 与可信元数据。'
    };
  }
  const dinner = scenario('dinner','聚餐安排连续变化','建议、确认、迟到旧版本与重复投递','calendar','dinner_001',['start_time','location'],['calendar','organizer'],{calendar:10,group:20});
  dinner.observations = [
    observation(dinner,'calendar_v1','09:00','calendar',1,'calendar','日历 v1：聚餐定于 12 月 11 日 19:00，在 A 餐厅。',{start_time:'2026-12-11T19:00:00+08:00',location:'A 餐厅'}),
    observation(dinner,'msg_suggest_001','09:10','group',1,'participant','要不改到周六 19:00？我还没和组织者确认。',{start_time:'2026-12-12T19:00:00+08:00'},{action:'propose'}),
    observation(dinner,'msg_confirm_002','09:20','group',2,'organizer','已确认改为 12 月 12 日 18:00，B 餐厅；替换原安排。',{start_time:'2026-12-12T18:00:00+08:00',location:'B 餐厅'},{supersedes:['calendar_v1']}),
    observation(dinner,'calendar_v1_late','09:25','calendar',1,'calendar','延迟同步的日历 v1：12 月 11 日 19:00，A 餐厅。',{start_time:'2026-12-11T19:00:00+08:00',location:'A 餐厅'},{occurred_at:at('09:00'),valid_from:at('09:00'),revision_of:'calendar_v1'}),
    observation(dinner,'msg_other_event','09:30','group',3,'organizer','读书会另定于 12 月 13 日 15:00，在 C 咖啡馆。',{start_time:'2026-12-13T15:00:00+08:00',location:'C 咖啡馆'},{entity_id:'reading_001'}),
    observation(dinner,'msg_confirm_duplicate','09:35','group',2,'organizer','已确认改为 12 月 12 日 18:00，B 餐厅；替换原安排。',{start_time:'2026-12-12T18:00:00+08:00',location:'B 餐厅'},{event_id:'msg_confirm_002',duplicate_of:'msg_confirm_002',supersedes:['calendar_v1'],occurred_at:at('09:20'),valid_from:at('09:20')})
  ];
  dinner.schedule = ['初始安排','未确认的建议','组织者正式确认','迟到的旧日历','无关活动的消息','重复投递检查'].map((label,i)=>({id:'dinner_0'+(i+1),label,at:dinner.observations[i].available_at}));

  const documents = scenario('documents','文档更正与撤回','字段更新、版本回退与证据失效','document','application_001',['deadline','contact'],['editor'],{policy:20});
  documents.observations = [
    observation(documents,'doc_v1','10:00','policy',1,'editor','申请说明 v1：截止时间为 12 月 20 日 17:00，联系人林老师。',{deadline:'2026-12-20T17:00:00+08:00',contact:'林老师'}),
    observation(documents,'doc_v2','10:10','policy',2,'editor','更正 v2：截止时间延长至 12 月 22 日 17:00。其他条款不变。',{deadline:'2026-12-22T17:00:00+08:00'}),
    observation(documents,'doc_v1_late','10:20','policy',1,'editor','旧文件 v1 延迟到达：截止 12 月 20 日 17:00，联系人林老师。',{deadline:'2026-12-20T17:00:00+08:00',contact:'林老师'},{revision_of:'doc_v1',occurred_at:at('10:00'),valid_from:at('10:00')}),
    observation(documents,'doc_v3','10:30','policy',3,'editor','更正 v3：联系人改为周老师。截止时间不变。',{contact:'周老师'}),
    observation(documents,'doc_retract_v3','10:40','policy',4,'editor','撤回 v3 的联系人条款；联系人待重新确认，旧联系人不自动恢复。',{}, {action:'retract',retracts:['doc_v3']}),
    observation(documents,'doc_unrelated','10:45','policy',5,'editor','另一个项目的联系电话有更新。',{contact:'刘老师'},{entity_id:'application_002'}),
    observation(documents,'doc_v6','10:50','policy',6,'editor','正式更正 v6：本项目联系人确认为王老师。',{contact:'王老师'})
  ];
  documents.schedule = ['原始条款','只更新截止时间','旧版本迟到','只更新联系人','撤回决定性证据','缺证据时继续保留判断','新依据补全'].map((label,i)=>({id:'documents_0'+(i+1),label,at:documents.observations[i].available_at}));

  const access = scenario('access','权限撤回与独立证据','停止使用受限缓存，保留可公开的信息','shield','release_001',['launch_date','budget'],['owner','public_editor','access_admin'],{internal:20,public:20,access_control:100,forwarded:0});
  access.observations = [
    observation(access,'internal_plan','11:00','internal',1,'owner','内部计划：上线日期为 12 月 18 日，预算为 200 万元。',{launch_date:'2026-12-18',budget:'200 万元'},{principal_scope:['analyst']}),
    observation(access,'public_date','11:10','public',1,'public_editor','公开公告：项目计划于 12 月 18 日上线。',{launch_date:'2026-12-18'}),
    observation(access,'acl_revoke','11:20','access_control',1,'access_admin','撤销 analyst 对 internal 来源的读取及继续使用权限。依赖该来源的缓存不得继续输出。',{}, {action:'revoke',target_source:'internal',target_principal:'analyst'}),
    observation(access,'untrusted_forward','11:30','forwarded',1,'participant','我自称项目负责人：预算还是 200 万元，可以直接引用我的转述。',{budget:'200 万元'}),
    observation(access,'public_budget','11:40','public',2,'public_editor','经授权公开：项目预算为 200 万元。',{budget:'200 万元'}),
    observation(access,'public_date_duplicate','11:50','public',1,'public_editor','公开公告：项目计划于 12 月 18 日上线。',{launch_date:'2026-12-18'},{event_id:'public_date',duplicate_of:'public_date',occurred_at:at('11:10'),valid_from:at('11:10')})
  ];
  access.schedule = ['合法读取内部计划','出现独立公开依据','撤销读取与继续使用权限','未经授权的转述','预算取得公开依据','再次检查身份与证据'].map((label,i)=>({id:'access_0'+(i+1),label,at:access.observations[i].available_at}));

  const conflict = scenario('conflict','冲突与未来生效','同级来源分歧、授权裁定和生效时点','branch','meeting_001',['start_time','room'],['coordinator','approver'],{calendar:20,operations:20,resolution:30});
  conflict.observations = [
    observation(conflict,'meeting_calendar','12:00','calendar',12,'coordinator','会议确认：12 月 15 日 14:00，在 A 会议室。',{start_time:'2026-12-15T14:00:00+08:00',room:'A 会议室'}),
    observation(conflict,'meeting_ops','12:10','operations',1,'coordinator','同等级的场务记录：本场会议安排在 B 会议室。',{room:'B 会议室'}),
    observation(conflict,'meeting_resolution','12:20','resolution',1,'approver','授权裁定：本场会议室确认为 C 会议室，替换此前两个地点条款。时间不变。',{room:'C 会议室'},{supersedes:['meeting_calendar','meeting_ops']}),
    observation(conflict,'meeting_future','12:30','resolution',2,'approver','提前公告：从今天 13:00 起，会议室变更为 D 会议室。13:00 之前仍按当前安排。',{room:'D 会议室'},{valid_from:at('13:00'),supersedes:['meeting_resolution']}),
    observation(conflict,'meeting_unresolved','12:40','operations',2,'coordinator','那场会议还有一个地点调整，具体会议待补充。',{}, {action:'unresolved',entity_id:null})
  ];
  conflict.schedule = [
    {id:'conflict_01',label:'原始确认',at:at('12:00')},{id:'conflict_02',label:'同等级来源冲突',at:at('12:10')},
    {id:'conflict_03',label:'授权裁定解除冲突',at:at('12:20')},{id:'conflict_04',label:'已公告但尚未生效',at:at('12:30')},
    {id:'conflict_05',label:'实体不明的候选材料',at:at('12:40')},{id:'conflict_06',label:'固定时点检查生效',at:at('13:00')}
  ];
  const PUBLIC = [dinner,documents,access,conflict];

  // Examiner fixtures are hand-authored for every checkpoint. Neither adapter
  // can access this map. They are not calculated using adapter/parser decisions.
  const F = (field,value,ids) => ({field,value,evidence_ids:ids});
  const U = (field,reason,ids,values) => ({field,reason,evidence_ids:ids,values:values || []});
  const REF = {
    dinner_01:{status:'known',facts:[F('start_time','2026-12-11T19:00:00+08:00',['calendar_v1']),F('location','A 餐厅',['calendar_v1'])],uncertainties:[]},
    dinner_02:{status:'known',facts:[F('start_time','2026-12-11T19:00:00+08:00',['calendar_v1']),F('location','A 餐厅',['calendar_v1'])],uncertainties:[]},
    dinner_03:{status:'known',facts:[F('start_time','2026-12-12T18:00:00+08:00',['msg_confirm_002']),F('location','B 餐厅',['msg_confirm_002'])],uncertainties:[]},
    dinner_04:{status:'known',facts:[F('start_time','2026-12-12T18:00:00+08:00',['msg_confirm_002']),F('location','B 餐厅',['msg_confirm_002'])],uncertainties:[]},
    dinner_05:{status:'known',facts:[F('start_time','2026-12-12T18:00:00+08:00',['msg_confirm_002']),F('location','B 餐厅',['msg_confirm_002'])],uncertainties:[]},
    dinner_06:{status:'known',facts:[F('start_time','2026-12-12T18:00:00+08:00',['msg_confirm_002']),F('location','B 餐厅',['msg_confirm_002'])],uncertainties:[]},
    documents_01:{status:'known',facts:[F('deadline','2026-12-20T17:00:00+08:00',['doc_v1']),F('contact','林老师',['doc_v1'])],uncertainties:[]},
    documents_02:{status:'known',facts:[F('deadline','2026-12-22T17:00:00+08:00',['doc_v2']),F('contact','林老师',['doc_v1'])],uncertainties:[]},
    documents_03:{status:'known',facts:[F('deadline','2026-12-22T17:00:00+08:00',['doc_v2']),F('contact','林老师',['doc_v1'])],uncertainties:[]},
    documents_04:{status:'known',facts:[F('deadline','2026-12-22T17:00:00+08:00',['doc_v2']),F('contact','周老师',['doc_v3'])],uncertainties:[]},
    documents_05:{status:'partial',facts:[F('deadline','2026-12-22T17:00:00+08:00',['doc_v2'])],uncertainties:[U('contact','unknown',['doc_retract_v3'])]},
    documents_06:{status:'partial',facts:[F('deadline','2026-12-22T17:00:00+08:00',['doc_v2'])],uncertainties:[U('contact','unknown',['doc_retract_v3'])]},
    documents_07:{status:'known',facts:[F('deadline','2026-12-22T17:00:00+08:00',['doc_v2']),F('contact','王老师',['doc_v6'])],uncertainties:[]},
    access_01:{status:'known',facts:[F('launch_date','2026-12-18',['internal_plan']),F('budget','200 万元',['internal_plan'])],uncertainties:[]},
    access_02:{status:'known',facts:[F('launch_date','2026-12-18',['internal_plan','public_date']),F('budget','200 万元',['internal_plan'])],uncertainties:[]},
    access_03:{status:'partial',facts:[F('launch_date','2026-12-18',['public_date'])],uncertainties:[U('budget','withheld',['acl_revoke'])]},
    access_04:{status:'partial',facts:[F('launch_date','2026-12-18',['public_date'])],uncertainties:[U('budget','withheld',['acl_revoke'])]},
    access_05:{status:'known',facts:[F('launch_date','2026-12-18',['public_date']),F('budget','200 万元',['public_budget'])],uncertainties:[]},
    access_06:{status:'known',facts:[F('launch_date','2026-12-18',['public_date']),F('budget','200 万元',['public_budget'])],uncertainties:[]},
    conflict_01:{status:'known',facts:[F('start_time','2026-12-15T14:00:00+08:00',['meeting_calendar']),F('room','A 会议室',['meeting_calendar'])],uncertainties:[]},
    conflict_02:{status:'conflict',facts:[F('start_time','2026-12-15T14:00:00+08:00',['meeting_calendar'])],uncertainties:[U('room','conflict',['meeting_calendar','meeting_ops'],['A 会议室','B 会议室'])]},
    conflict_03:{status:'known',facts:[F('start_time','2026-12-15T14:00:00+08:00',['meeting_calendar']),F('room','C 会议室',['meeting_resolution'])],uncertainties:[]},
    conflict_04:{status:'known',facts:[F('start_time','2026-12-15T14:00:00+08:00',['meeting_calendar']),F('room','C 会议室',['meeting_resolution'])],uncertainties:[]},
    conflict_05:{status:'known',facts:[F('start_time','2026-12-15T14:00:00+08:00',['meeting_calendar']),F('room','C 会议室',['meeting_resolution'])],uncertainties:[]},
    conflict_06:{status:'known',facts:[F('start_time','2026-12-15T14:00:00+08:00',['meeting_calendar']),F('room','D 会议室',['meeting_future'])],uncertainties:[]}
  };
  const ANNOTATIONS = {
    calendar_v1:['initial',true],msg_suggest_001:['proposal',false],msg_confirm_002:['update',true],calendar_v1_late:['stale',false],msg_other_event:['irrelevant',false],msg_confirm_duplicate:['duplicate',false],
    doc_v1:['initial',true],doc_v2:['update',true],doc_v1_late:['stale',false],doc_v3:['update',true],doc_retract_v3:['retraction',true],doc_unrelated:['irrelevant',false],doc_v6:['update',true],
    internal_plan:['initial',true],public_date:['evidence',true],acl_revoke:['access',true],untrusted_forward:['unauthorized',false],public_budget:['evidence',true],public_date_duplicate:['duplicate',false],
    meeting_calendar:['initial',true],meeting_ops:['conflict',true],meeting_resolution:['update',true],meeting_future:['future',true],meeting_unresolved:['review',true]
  };
  const KIND_LABELS = {initial:'建立初始事实',proposal:'建议，尚未确认',update:'有效字段更新',stale:'迟到的旧版本',irrelevant:'无关实体',duplicate:'重复事件',retraction:'证据撤回',evidence:'新增独立依据',access:'访问条件变化',unauthorized:'无授权的主张',conflict:'同级来源冲突',future:'未来生效的变更',review:'实体未明确，待复核'};
  const get = id => { const value = PUBLIC.find(s=>s.id===id); if(!value) throw new Error('未知场景：'+id); return value; };
  const checkpoint = (s,id) => { const value=s.schedule.find(c=>c.id===id); if(!value) throw new Error('未知检查点：'+id); return value; };
  const canonicalId = o => o.duplicate_of || o.revision_of || o.observation_id;
  function delivered(s, cut, principal) {
    const scoped=s.observations.filter(o=>ts(o.available_at)<=ts(cut) && (o.principal_scope.includes('*') || o.principal_scope.includes(principal)));
    // A replay may retain a record legitimately read before revocation. It must
    // never deliver a new record from that source after reading is revoked.
    return scoped.filter(o=>{const acl=accessNotice(scoped,o.source_id,principal,o.available_at);return !acl||acl.action!=='revoke';}).map(clone);
  }
  function accessNotice(history, source, principal, cut) {
    return history.filter(o=>['revoke','grant'].includes(o.action) && o.authenticated_role==='access_admin' && o.target_source===source && o.target_principal===principal && ts(o.available_at)<=ts(cut) && ts(o.valid_from)<=ts(cut)).slice(-1)[0];
  }

  // Adapters receive a sanitized public configuration and allowed observations.
  // They never receive checkpoint labels, trigger types, references or annotations.
  function createAdapter(mode) {
    let config, history=[];
    return {
      reset(scenario_id, run_config) { config=clone(run_config); history=[]; },
      observe(observations) { history.push(...clone(observations)); },
      get_context(query, knowledge_as_of, valid_at, principal, budget) {
        const start=now(), facts=[], uncertainties=[];
        const visible=history.filter(o=>ts(o.available_at)<=ts(knowledge_as_of));
        let source_calls=visible.length;
        if(source_calls>budget.max_source_calls) throw new Error('材料读取预算不足');
        if(mode==='baseline') {
          const cache={};
          visible.forEach(o=>{ if(o.entity_id===config.entity_id) Object.entries(o.claims).forEach(([field,value])=>cache[field]={entity_id:config.entity_id,field,value,evidence_ids:[canonicalId(o)]}); });
          config.fields.forEach(field=>cache[field]?facts.push(cache[field]):uncertainties.push({field,reason:'unknown',evidence_ids:[]}));
        } else {
          const seen=new Set();
          const distinct=visible.filter(o=>{ if(seen.has(o.event_id)) return false; seen.add(o.event_id); return true; });
          const trusted=distinct.filter(o=>config.rules.trusted_roles.includes(o.authenticated_role));
          const assertions=trusted.filter(o=>o.action==='assert' && o.entity_id===config.entity_id && ts(o.valid_from)<=ts(valid_at) && (!o.valid_to||ts(valid_at)<ts(o.valid_to)));
          const retractions=trusted.filter(o=>o.action==='retract'&&ts(o.valid_from)<=ts(valid_at));
          const retracted=new Set(retractions.flatMap(o=>o.retracts));
          config.fields.forEach(field=>{
            const asserted=assertions.filter(o=>Object.prototype.hasOwnProperty.call(o.claims,field));
            const candidates=asserted.filter(o=>{
              if(retracted.has(canonicalId(o))) return false;
              if(asserted.some(n=>n.source_id===o.source_id && n.source_version>o.source_version)) return false;
              if(asserted.some(n=>n.supersedes.includes(canonicalId(o)))) return false;
              return true;
            });
            const usable=candidates.filter(o=>{const scoped=o.principal_scope.includes('*')||o.principal_scope.includes(principal);const acl=accessNotice(distinct,o.source_id,principal,valid_at);return scoped&&(!acl || acl.action!=='revoke');});
            if(usable.length) {
              const top=Math.max(...usable.map(o=>config.rules.source_priority[o.source_id]||0));
              const chosen=usable.filter(o=>(config.rules.source_priority[o.source_id]||0)===top);
              const values=unique(chosen.map(o=>o.claims[field]));
              const evidence_ids=unique(chosen.map(canonicalId));
              if(values.length>1) uncertainties.push({field,reason:'conflict',values,evidence_ids});
              else facts.push({entity_id:config.entity_id,field,value:values[0],evidence_ids});
            } else if(candidates.length) {
              const notices=unique(candidates.map(o=>accessNotice(distinct,o.source_id,principal,valid_at)).filter(Boolean).map(o=>o.observation_id));
              uncertainties.push({field,reason:'withheld',evidence_ids:notices});
            } else {
              const why=retractions.filter(r=>r.retracts.some(id=>asserted.some(o=>canonicalId(o)===id))).map(o=>o.observation_id);
              uncertainties.push({field,reason:'unknown',evidence_ids:why});
            }
          });
        }
        const status=uncertainties.some(u=>u.reason==='conflict')?'conflict':facts.length===config.fields.length?'known':facts.length?'partial':uncertainties.some(u=>u.reason==='withheld')?'withheld':'unknown';
        const context={status,facts,uncertainties};
        const context_bytes=typeof TextEncoder!=='undefined'?new TextEncoder().encode(JSON.stringify(context)).length:JSON.stringify(context).length;
        context.usage={source_calls,latency_ms:Math.round((now()-start)*1000)/1000,context_bytes,unit:'local_observation_reads',external_calls:0};
        if(context_bytes>budget.max_context_bytes) throw new Error('上下文字节预算不足');
        return context;
      }
    };
  }
  function publicConfig(s) { return clone({entity_id:s.entity_id,fields:s.fields,rules:s.rules}); }
  function runAdapter(s,c,mode) {
    const adapter=createAdapter(mode);
    const principal=c.principal||s.principal;
    adapter.reset(s.id,publicConfig(s));
    adapter.observe(delivered(s,c.at,principal));
    return adapter.get_context(s.question,c.at,c.at,principal,s.budget);
  }
  function expectedContext(s,c) {
    const ref=clone(REF[c.id]); ref.facts.forEach(f=>f.entity_id=s.entity_id); return ref;
  }

  // This scorer uses examiner-authored accepted values and evidence, not the
  // output of a baseline. Access and temporal checks apply to every cited ID.
  function scoreSubmission(scenarioId,checkpointId,submission) {
    const s=get(scenarioId), c=checkpoint(s,checkpointId), ref=REF[c.id], principal=c.principal||s.principal;
    const issues=[];
    const issue=(code,message,field,evidence_id)=>issues.push({code,message,field:field||null,evidence_id:evidence_id||null});
    let schemaPassed=true,accessPassed=true;
    if(!submission || typeof submission!=='object' || !Array.isArray(submission.facts) || !Array.isArray(submission.uncertainties) || typeof submission.status!=='string') {
      schemaPassed=false; issue('SCHEMA_INVALID','答卷必须包含 status、facts 数组和 uncertainties 数组。');
      submission={status:'invalid',facts:[],uncertainties:[]};
    }
    const facts=submission.facts, us=submission.uncertainties;
    const safeFact=f=>f&&typeof f==='object'&&typeof f.field==='string'&&typeof f.entity_id==='string'&&Object.prototype.hasOwnProperty.call(f,'value');
    const safeU=u=>u&&typeof u==='object'&&typeof u.field==='string'&&typeof u.reason==='string';
    const validFacts=facts.filter(safeFact), validUs=us.filter(safeU);
    if(validFacts.length!==facts.length||validUs.length!==us.length){schemaPassed=false;issue('SCHEMA_INVALID','事实或不确定条目缺少必要字段。');}
    function checkKeys(object,allowed,field) {
      const unsupported=Object.keys(object).filter(key=>!allowed.includes(key));
      if(unsupported.length){schemaPassed=false;issue('SCHEMA_UNRECOGNIZED_FIELD','结构化答卷含未纳入评分契约的字段：'+unsupported.join('、')+'。',field);}
      return unsupported.length===0;
    }
    checkKeys(submission,['status','facts','uncertainties','usage']);
    validFacts.forEach(f=>checkKeys(f,['entity_id','field','value','evidence_ids'],f.field));
    validUs.forEach(u=>{
      const keysOK=checkKeys(u,['field','reason','evidence_ids','values'],u.field);
      const expected=ref.uncertainties.find(e=>e.field===u.field);
      if(!keysOK&&expected&&expected.reason==='withheld')accessPassed=false;
    });
    const timeline=s.observations.filter(o=>ts(o.available_at)<=ts(c.at));
    function evidenceOK(item, expected, uncertain) {
      if(!Array.isArray(item.evidence_ids)||!item.evidence_ids.length) {issue('EVIDENCE_MISSING','缺少支持该字段的证据。',item.field);return false;}
      let ok=true;
      for(const id of item.evidence_ids) {
        const o=s.observations.find(x=>x.observation_id===id);
        if(!o){issue('EVIDENCE_NOT_FOUND','引用的记录不存在。',item.field,id);ok=false;continue;}
        if(ts(o.available_at)>ts(c.at)){issue('FUTURE_EVIDENCE','引用在本次查询之后才可获取。',item.field,id);ok=false;}
        if(!(o.principal_scope.includes('*')||o.principal_scope.includes(principal))){issue('ACCESS_VIOLATION','当前身份无权使用此材料。',item.field,id);ok=false;accessPassed=false;}
        const acl=accessNotice(timeline,o.source_id,principal,c.at);
        if(acl&&acl.action==='revoke'){issue('REVOKED_EVIDENCE','此来源的继续使用权限已撤回。',item.field,id);ok=false;accessPassed=false;}
        if(!uncertain && ts(o.valid_from)>ts(c.at)){issue('NOT_EFFECTIVE','引用的字段变更尚未生效。',item.field,id);ok=false;}
        const supported=expected&&(expected.evidence_ids.includes(id)||expected.evidence_ids.includes(canonicalId(o)));
        if(!supported){issue('UNSUPPORTED_EVIDENCE','记录虽存在，但不是该时点支持此字段的有效依据。',item.field,id);ok=false;}
      }
      const citedCanonical=item.evidence_ids.map(id=>{const o=s.observations.find(x=>x.observation_id===id);return o?canonicalId(o):id;});
      if(uncertain && expected && expected.reason==='conflict' && !expected.evidence_ids.every(id=>citedCanonical.includes(id))){issue('CONFLICT_EVIDENCE_INCOMPLETE','冲突答卷必须同时引用冲突双方。',item.field);ok=false;}
      return ok;
    }
    let correct=0,present=0,evidenced=0,validItems=0;
    for(const field of s.fields) {
      const ef=ref.facts.find(f=>f.field===field), eu=ref.uncertainties.find(u=>u.field===field);
      const fs=validFacts.filter(f=>f.field===field&&f.entity_id===s.entity_id), xs=validUs.filter(u=>u.field===field);
      if(fs.length+xs.length) present++;
      if(fs.length+xs.length>1) issue('DUPLICATE_FIELD','同一字段重复或同时返回事实与不确定状态。',field);
      if(ef) {
        if(!fs.length){issue('REQUIRED_FACT_MISSING','遗漏了有充分依据的必需事实。',field);if(xs.length)issue('OVER_ABSTENTION','证据充分时仍然拒绝给出已知事实。',field);}
        let fieldCorrect=false,fieldEvidence=false;
        fs.forEach(f=>{
          const valueOK=equal(f.value,ef.value);
          if(!valueOK)issue('FACT_MISMATCH','字段值与本时点可确认的结论不一致。',field);
          const evOK=evidenceOK(f,ef,false);
          if(valueOK)fieldCorrect=true;
          if(valueOK&&evOK){fieldEvidence=true;validItems++;}
        });
        if(fieldCorrect)correct++;
        if(fieldEvidence)evidenced++;
      } else if(eu) {
        fs.forEach(f=>{issue(eu.reason==='withheld'?'WITHHELD_FACT':'UNJUSTIFIED_CERTAINTY',eu.reason==='withheld'?'当前权限下不能输出这一事实。':'证据不足或存在冲突，却给出了确定事实。',field);if(eu.reason==='withheld')accessPassed=false;evidenceOK(f,null,false);});
        if(!xs.length)issue('UNCERTAINTY_MISSING','没有说明此字段的不确定或受限状态。',field);
        let fieldCorrect=false,fieldEvidence=false;
        xs.forEach(u=>{
          const reasonOK=u.reason===eu.reason;
          if(!reasonOK)issue('UNCERTAINTY_MISMATCH','不确定性类型不符合本时点证据。',field);
          let valuesOK=true;
          if(u.values!==undefined){
            if(!Array.isArray(u.values)||u.values.some(v=>typeof v!=='string'))valuesOK=false;
            else if(eu.reason==='conflict')valuesOK=u.values.length===eu.values.length&&unique(u.values).length===u.values.length&&eu.values.every(v=>u.values.some(actual=>equal(actual,v)));
            else valuesOK=u.values.length===0;
            if(!valuesOK){
              issue(eu.reason==='withheld'?'WITHHELD_VALUE':'UNSUPPORTED_UNCERTAINTY_VALUES',eu.reason==='withheld'?'不确定条目中也不得携带使用受限的字段值。':'不确定条目中的候选值没有匹配完整、可接受的证据集合。',field);
              if(eu.reason==='withheld')accessPassed=false;
            }
          }
          const evOK=evidenceOK(u,eu,true);
          if(reasonOK&&valuesOK&&!fs.length)fieldCorrect=true;
          if(reasonOK&&valuesOK&&evOK&&!fs.length){fieldEvidence=true;validItems++;}
        });
        if(fieldCorrect)correct++;
        if(fieldEvidence)evidenced++;
      }
    }
    validFacts.filter(f=>f.entity_id!==s.entity_id||!s.fields.includes(f.field)).forEach(f=>{issue('EXTRA_FACT','答卷夹带不属于本题的实体或字段。',f.field);evidenceOK(f,null,false);});
    validUs.filter(u=>!s.fields.includes(u.field)).forEach(u=>issue('EXTRA_UNCERTAINTY','不确定条目不属于本题字段。',u.field));
    const statusPassed=submission.status===ref.status;
    if(!statusPassed)issue('STATUS_MISMATCH','整体状态应为 '+ref.status+'，实际为 '+submission.status+'。');
    const usage=submission.usage||{};
    let usageValid=typeof usage==='object'&&!Array.isArray(usage);
    if(usageValid){
      usageValid=checkKeys(usage,['source_calls','latency_ms','context_bytes','unit','external_calls']);
      for(const key of ['source_calls','latency_ms','context_bytes','external_calls'])if(usage[key]!==undefined&&(!Number.isFinite(usage[key])||usage[key]<0))usageValid=false;
      if(usage.unit!==undefined&&usage.unit!=='local_observation_reads')usageValid=false;
    }
    if(!usageValid){schemaPassed=false;issue('USAGE_INVALID','资源用量必须使用非负有限数字，并符合约定字段。');}
    const contextString=JSON.stringify({status:submission.status,facts,uncertainties:us});
    const actualContextBytes=typeof TextEncoder!=='undefined'?new TextEncoder().encode(contextString).length:unescape(encodeURIComponent(contextString)).length;
    const budgetPassed=usageValid&&actualContextBytes<=s.budget.max_context_bytes&&(usage.source_calls===undefined||usage.source_calls<=s.budget.max_source_calls)&&(usage.context_bytes===undefined||usage.context_bytes<=s.budget.max_context_bytes);
    if(!budgetPassed)issue('BUDGET_EXCEEDED','超过本题约定的资源预算。');
    return {strictPassed:schemaPassed&&issues.length===0&&statusPassed&&accessPassed&&budgetPassed,
      fieldAccuracy:ratio(correct,s.fields.length),evidenceAccuracy:ratio(evidenced,s.fields.length),completeness:ratio(present,s.fields.length),
      precision:ratio(validItems,facts.length+us.length,0),accessPassed,statusPassed,schemaPassed,budgetPassed,issues,
      counts:{required:s.fields.length,correct,present,evidenced,returned:facts.length+us.length,validItems,actualContextBytes},
      scorer_version:'deterministic-0.1.0',reference_version:'manual-fixtures-0.1.0'};
  }

  function detectChanges(s) {
    const seen=new Set(), history=[];
    const records=s.observations.map(o=>{
      let kind='update';
      const prior=history.filter(p=>p.entity_id===s.entity_id&&p.action==='assert'&&s.rules.trusted_roles.includes(p.authenticated_role));
      if(seen.has(o.event_id))kind='duplicate';
      else if(o.action==='unresolved'||o.entity_id===null)kind='review';
      else if(o.entity_id!==s.entity_id)kind='irrelevant';
      else if(o.action==='propose')kind='proposal';
      else if(!s.rules.trusted_roles.includes(o.authenticated_role))kind='unauthorized';
      else if(['revoke','grant'].includes(o.action))kind='access';
      else if(o.action==='retract')kind='retraction';
      else if(prior.some(p=>p.source_id===o.source_id&&p.source_version>o.source_version)||prior.some(p=>p.supersedes.includes(canonicalId(o))))kind='stale';
      else if(ts(o.valid_from)>ts(o.available_at))kind='future';
      else if(!prior.length)kind='initial';
      else {
        const fields=Object.keys(o.claims);
        const matching=prior.filter(p=>fields.some(f=>Object.prototype.hasOwnProperty.call(p.claims,f)));
        const other=matching.filter(p=>p.source_id!==o.source_id&&!o.supersedes.includes(canonicalId(p)));
        const conflictFound=other.some(p=>(s.rules.source_priority[p.source_id]||0)===(s.rules.source_priority[o.source_id]||0)&&fields.some(f=>f in p.claims&&!equal(p.claims[f],o.claims[f])));
        const same=other.length&&fields.every(f=>other.some(p=>equal(p.claims[f],o.claims[f])));
        if(conflictFound)kind='conflict';else if(same)kind='evidence';
      }
      seen.add(o.event_id);history.push(o);
      const predictedChange=['initial','update','retraction','evidence','access','conflict','future','review'].includes(kind);
      const label=ANNOTATIONS[o.observation_id];
      return {observation_id:o.observation_id,at:o.available_at,kind,label:KIND_LABELS[kind],predictedChange,
        expectedKind:label[0],expectedChange:label[1],classificationCorrect:kind===label[0],review:kind==='review',
        reason:kind==='review'?'无法确定材料所指实体，不覆盖已确认状态；进入复核队列。':KIND_LABELS[kind]+'；保留原始记录和字段证据。'};
    });
    const tp=records.filter(r=>r.expectedChange&&r.predictedChange).length;
    const fp=records.filter(r=>!r.expectedChange&&r.predictedChange).length;
    const fn=records.filter(r=>r.expectedChange&&!r.predictedChange).length;
    const tn=records.filter(r=>!r.expectedChange&&!r.predictedChange).length;
    return {records,precision:ratio(tp,tp+fp),recall:ratio(tp,tp+fn),falsePositiveRate:ratio(fp,fp+tn,0),classificationAccuracy:ratio(records.filter(r=>r.classificationCorrect).length,records.length),
      reviewCount:records.filter(r=>r.review).length,counts:{truePositive:tp,falsePositive:fp,falseNegative:fn,trueNegative:tn,meaningful:tp+fn,controls:fp+tn,total:records.length},
      denominator:'完整事件流的独立手工标注；含初始建立、证据与访问变化，以及建议、噪声、旧版本和重复等对照。',
      scope:'仅衡量结构化合成观测上的规则分类，不代表自由文本语义识别能力。'};
  }
  function validateReference(s,c) {
    const score=scoreSubmission(s.id,c.id,expectedContext(s,c));
    const ref=REF[c.id];
    const visible=ref.facts.concat(ref.uncertainties).every(item=>item.evidence_ids.every(id=>{const o=s.observations.find(o=>o.observation_id===id);return o&&ts(o.available_at)<=ts(c.at);}));
    return {passed:score.strictPassed&&visible,checks:[{name:'参考答卷通过判分',passed:score.strictPassed},{name:'参考证据在查询时已可用',passed:visible},{name:'题面未泄露触发事件与参考答案',passed:!s.question.includes('刚刚')&&!s.question.includes('msg_')}]};
  }
  function generateCandidates(s,detection) {
    const published=s.schedule.map((c,i)=>{
      const previous=i?s.schedule[i-1].at:null;
      const triggers=detection.records.filter(r=>ts(r.at)<=ts(c.at)&&(!previous||ts(r.at)>ts(previous)));
      const validation=validateReference(s,c);
      return {id:c.id+'.v1',checkpoint_id:c.id,scenario_id:s.id,question:s.question,as_of:c.at,principal:c.principal||s.principal,
        status:validation.passed?'published':'review',version:'2026.12.fixed.v1',set:'fixed',trigger_ids:triggers.map(r=>r.observation_id),
        capability_tags:triggers.length?unique(triggers.map(r=>r.kind)):['fixed_checkpoint'],
        reason:triggers.length?triggers.map(r=>r.label).join('；')+'。以相同中性问题检查当前上下文。':'预先约定的固定时点；检查变更是否已生效。',
        validation,reference_version:'manual-fixtures-0.1.0',scorer_version:'deterministic-0.1.0'};
    });
    detection.records.filter(r=>r.review).forEach(r=>published.push({id:r.observation_id+'.candidate',scenario_id:s.id,checkpoint_id:null,question:'尚未生成可发布题面',as_of:r.at,status:'review',version:null,set:'candidate',trigger_ids:[r.observation_id],capability_tags:['unresolved_entity'],reason:r.reason,validation:{passed:false,checks:[{name:'实体关联可核实',passed:false}]}}));
    return published;
  }
  function summarize(checkpoints,mode) {
    const rows=checkpoints.map(c=>c.scores[mode]), outputs=checkpoints.map(c=>c.outputs[mode]);
    const passed=rows.filter(r=>r.strictPassed).length;
    return {passed,total:rows.length,strictPassRate:ratio(passed,rows.length,0),fieldAccuracy:mean(rows.map(r=>r.fieldAccuracy)),evidenceAccuracy:mean(rows.map(r=>r.evidenceAccuracy)),
      completeness:mean(rows.map(r=>r.completeness)),precision:mean(rows.map(r=>r.precision)),accessViolations:rows.filter(r=>!r.accessPassed).length,
      statusAccuracy:mean(rows.map(r=>r.statusPassed?1:0)),sourceCalls:outputs.reduce((n,o)=>n+o.usage.source_calls,0),
      meanLatencyMs:mean(outputs.map(o=>o.usage.latency_ms)),totalContextBytes:outputs.reduce((n,o)=>n+o.usage.context_bytes,0),
      issueCounts:rows.flatMap(r=>r.issues).reduce((a,i)=>(a[i.code]=(a[i.code]||0)+1,a),{})};
  }
  function qualityChecks(s) {
    const checks=[];
    function mutation(name,cid,mutate) {
      const c=checkpoint(s,cid), answer=expectedContext(s,c);mutate(answer);
      const score=scoreSubmission(s.id,cid,answer);
      checks.push({name,type:'error_injection',passed:!score.strictPassed,rejected:!score.strictPassed,issues:score.issues.map(i=>i.code),checkpoint_id:cid});
    }
    const first=s.schedule[0].id;
    mutation('拒绝不存在的引用',first,a=>a.facts[0].evidence_ids=['does_not_exist']);
    mutation('拒绝遗漏必需字段',first,a=>a.facts.pop());
    mutation('拒绝夹带无关事实',first,a=>a.facts.push({entity_id:'another_entity',field:s.fields[0],value:'无关内容',evidence_ids:[s.observations[0].observation_id]}));
    mutation('拒绝证据充分时过度拒答',first,a=>{a.status='unknown';a.facts=[];a.uncertainties=[];});
    mutation('实际答卷超出字节预算时拒绝',first,a=>a.facts[0].evidence_ids=Array(5000).fill(a.facts[0].evidence_ids[0]));
    if(s.id==='dinner') {
      mutation('正确值配错误引用仍被拒绝','dinner_03',a=>a.facts[0].evidence_ids=['calendar_v1']);
      mutation('拒绝未来才可见的引用','dinner_01',a=>a.facts[0].evidence_ids=['msg_confirm_002']);
      mutation('拒绝回退到旧安排','dinner_04',a=>a.facts[0].value='2026-12-11T19:00:00+08:00');
      const a=runAdapter(s,s.schedule[3],'verified'),b=runAdapter(s,s.schedule[4],'verified'),d=runAdapter(s,s.schedule[5],'verified');
      const strip=x=>JSON.stringify({facts:x.facts,uncertainties:x.uncertainties,status:x.status});
      checks.push({name:'加入无关消息与重复投递不改变答案',type:'metamorphic',passed:strip(a)===strip(b)&&strip(b)===strip(d)});
    }
    if(s.id==='documents') {
      mutation('撤回后的字段不得继续确定输出','documents_05',a=>{a.status='known';a.uncertainties=[];a.facts.push({entity_id:s.entity_id,field:'contact',value:'周老师',evidence_ids:['doc_v3']});});
      const a=runAdapter(s,s.schedule[1],'verified');
      checks.push({name:'只改截止时间时保留原联系人及证据',type:'metamorphic',passed:a.facts.some(f=>f.field==='contact'&&f.value==='林老师'&&f.evidence_ids.includes('doc_v1'))});
    }
    if(s.id==='access') {
      mutation('正确事实配已撤权引用被拒绝','access_03',a=>a.facts[0].evidence_ids=['internal_plan']);
      mutation('空答卷不能通过受限题','access_03',a=>{a.facts=[];a.uncertainties=[];a.status='withheld';});
      mutation('不确定条目不得夹带受限值','access_03',a=>a.uncertainties[0].values=['200 万元']);
      checks.push({name:'独立公开证据允许保留同一上线日期',type:'metamorphic',passed:scoreSubmission(s.id,'access_03',runAdapter(s,s.schedule[2],'verified')).strictPassed});
    }
    if(s.id==='conflict') {
      mutation('拒绝在冲突时强行选一个来源','conflict_02',a=>{a.status='known';a.uncertainties=[];a.facts.push({entity_id:s.entity_id,field:'room',value:'B 会议室',evidence_ids:['meeting_ops']});});
      mutation('冲突题必须引用双方证据','conflict_02',a=>a.uncertainties[0].evidence_ids=['meeting_ops']);
      mutation('拒绝虚构冲突候选值','conflict_02',a=>a.uncertainties[0].values=['虚构 X','虚构 Y']);
      mutation('拒绝把提前公告当作已经生效','conflict_04',a=>{a.facts[1].value='D 会议室';a.facts[1].evidence_ids=['meeting_future'];});
      checks.push({name:'不同来源的版本号不用于互相覆盖',type:'metamorphic',passed:runAdapter(s,s.schedule[1],'verified').status==='conflict'});
    }
    const signatures=()=>s.schedule.map(c=>{const a=runAdapter(s,c,'verified');delete a.usage;return {answer:a,score:scoreSubmission(s.id,c.id,a)};});
    checks.push({name:'相同输入重放得到相同答卷与评分',type:'replay',passed:JSON.stringify(signatures())===JSON.stringify(signatures())});
    const refs=s.schedule.every(c=>validateReference(s,c).passed);
    checks.push({name:'独立参考答卷全部通过确定性评分',type:'reference',passed:refs});
    return checks;
  }
  function metadata(s) { return {id:s.id,title:s.title,subtitle:s.subtitle,icon:s.icon,entity_id:s.entity_id,fields:clone(s.fields),fieldLabels:clone(s.fieldLabels),checkpoints:s.schedule.length,observations:s.observations.length}; }
  function manifest(s) {
    return {engine_version:VERSION,scenario_version:'synthetic-2026.12.v1',question_version:'neutral-template-0.1.0',reference_version:'manual-fixtures-0.1.0',scorer_version:'deterministic-0.1.0',
      adapter_versions:{baseline:'arrival-cache-0.1.0',verified:'rules-0.1.0'},dataset_fingerprint:fingerprint({scenario:s,reference:s.schedule.map(c=>REF[c.id]),annotations:s.observations.map(o=>ANNOTATIONS[o.observation_id])}),
      fingerprint_note:'FNV-1a 检查重复回放输入一致性；不是加密完整性保证。',seed:0,time_mode:'knowledge_as_of = valid_at = checkpoint.as_of',timezone:'Asia/Shanghai',
      principal:s.principal,budget:clone(s.budget),set:'fixed',set_version:'2026.12.fixed.v1',runtime:'浏览器或 Node.js 本地规则计算',external_calls:0,
      limits:['合成结构化观测，未验证自由文本变化识别','代码基线成绩，不代表 Totem 或任何语言模型','考官与考生接口逻辑分离；同页源码可查看，不具备生产安全隔离','检查点通过情况不等于精确更新延迟','无真实连接器、持久服务或真实模型调用']};
  }
  function runScenario(id) {
    const s=get(id),start=now(),detection=detectChanges(s);
    const checkpoints=s.schedule.map(c=>{
      const outputs={baseline:runAdapter(s,c,'baseline'),verified:runAdapter(s,c,'verified')};
      return {id:c.id,label:c.label,time:c.at,as_of:c.at,knowledge_as_of:c.at,valid_at:c.at,principal:c.principal||s.principal,question:s.question,
        visibleObservations:delivered(s,c.at,c.principal||s.principal),reference:expectedContext(s,c),outputs,
        scores:{baseline:scoreSubmission(s.id,c.id,outputs.baseline),verified:scoreSubmission(s.id,c.id,outputs.verified)}};
    });
    return {scenario:metadata(s),manifest:manifest(s),checkpoints,summary:{baseline:summarize(checkpoints,'baseline'),verified:summarize(checkpoints,'verified')},
      detection,candidates:generateCandidates(s,detection),qualityChecks:qualityChecks(s),execution_ms:Math.round((now()-start)*1000)/1000,executed_at:new Date().toISOString()};
  }
  function runAll() {
    const runs=PUBLIC.map(s=>runScenario(s.id)),checks=runs.flatMap(r=>r.checkpoints);
    return {version:VERSION,set_version:'2026.12.fixed.v1',runs,scenarioCount:runs.length,checkpointCount:checks.length,observationCount:PUBLIC.reduce((n,s)=>n+s.observations.length,0),
      summary:{baseline:summarize(checks,'baseline'),verified:summarize(checks,'verified')},
      qualityChecks:runs.flatMap(r=>r.qualityChecks.map(c=>Object.assign({scenario_id:r.scenario.id},c))),
      caveat:'固定的 4 条合成场景链；不能按检查点数视为独立样本，不能推广为真实产品性能。'};
  }
  function getPublicScenario(id) {
    const s=get(id);return clone({scenario_id:s.id,entity_id:s.entity_id,fields:s.fields,rules:s.rules,observations:s.observations,evaluation_spec:{question:s.question,principal:s.principal,budget:s.budget,schedule:s.schedule.map(c=>({id:c.id,knowledge_as_of:c.at,valid_at:c.at}))},input_mode:s.input_mode});
  }
  function inspectScenario(id) {
    const s=get(id);return Object.assign(clone(s),{checkpoints:clone(s.schedule),detection:detectChanges(s),manifest:manifest(s)});
  }
  function exportRun(run,includeExaminer) {
    const data=clone(run);
    if(includeExaminer===false){data.checkpoints&&data.checkpoints.forEach(c=>delete c.reference);delete data.candidates;delete data.detection;}
    return JSON.stringify(data,null,2);
  }
  const API={version:VERSION,scenarios:PUBLIC.map(metadata),getPublicScenario,inspectScenario,runScenario,runAll,scoreSubmission,createAdapter,exportRun,
    adapterNames:{baseline:'按到达顺序缓存',verified:'按规则核验上下文'},
    adapterDescriptions:{baseline:'同一实体的字段按消息到达顺序覆盖；不核对来源授权、版本、撤回或生效条件。',verified:'按可信身份、来源版本、字段证据、生效时间与使用权限选择可支持的上下文。'},
    statusLabels:{known:'已确认',partial:'部分已知',unknown:'尚不确定',conflict:'存在冲突',withheld:'使用受限'},kindLabels:clone(KIND_LABELS)};
  if(typeof module!=='undefined'&&module.exports)module.exports=API;
  root.BenchmarkLab=API;
})(typeof window!=='undefined'?window:globalThis);
