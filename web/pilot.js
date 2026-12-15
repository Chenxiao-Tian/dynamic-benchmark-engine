const $=id=>document.getElementById(id)
const el=(tag,txt='',cls='')=>{const n=document.createElement(tag);n.textContent=txt;n.className=cls;return n}
const outcome={waiting:'已冻结',ready:'可预览',abstain:'拒选',clarify:'待澄清',blocked:'已拦截',unchanged:'未重放'}
const action={start:'启动任务',replan:'重组试卷',refresh:'刷新参考',skip:'保留原结果',stop:'停止任务',clarify:'等待确认'}
const why={conflict:'两次独立解读的必需项或禁项不一致',missing_goal:'缺少明确目标',unresolved_evidence:'需要补充可核验的依据',expectation_conflict:'目标与现有事实冲突',evidence_inactive:'证据已过期',paper_frozen:'试卷已冻结，尚未读取候选',initial_goal:'已确认初始目标',dependency_changed:'任务依赖的事实已更正',goal_changed:'任务要求发生变化',policy_denied:'商家可用范围未覆盖必需项',unchanged:'无有效变化，保持原决定',recheck_failed:'复核时条件已变化，本次无可用输出',expired:'证据失效',revoked:'已撤回授权',no_evidence:'缺少有效授权或凭证',no_eligible_paper:'没有通过审查的试卷',no_eligible_package:'没有通过审查的信息包',goal_ambiguous:'需求存在冲突或信息不足',unresolved_goal:'目标需进一步确认',highest_eligible_score:'入选',eligible:'合格',missing:'缺必需项',promoted:'将偏好作为硬条件',unrelated:'含无关项',forbidden:'含禁用项',unrelated_bonus:'无关偏好',question_mismatch:'题干不一致'}
let data
const title=k=>why[k]||k
const field=k=>data.labels[$('scene').value][k]||k
const list=fields=>fields?.map(field).join('、')||'—'
const block=heading=>{const n=el('section');n.append(el('h2',heading));$('result').append(n);return n}
function table(head,rows){
 const t=el('table'),h=el('tr')
 head.forEach(k=>h.append(el('th',k)));t.append(h)
 for(const [active,...values] of rows){
  const tr=el('tr','',active?'active':'')
  values.forEach(v=>tr.append(el('td',v??'—')));t.append(tr)
 }
 return t
}
function details(section,title,content){
 const more=el('details'),wrap=el('div');wrap.append(content)
 more.append(el('summary',title),wrap);section.append(more)
}
function render(r){
 $('result').replaceChildren()
 const t=r.trigger,p=r.papers||[],q=r.packages||[],selected=p.find(x=>x.selected)
 const top=block('01　触发与判定'),metrics=el('div','','metrics')
 for(const [name,val] of [['本次动作',action[t.action]],['候选试卷',p.length+' 份'],['最终状态',outcome[r.status]]]){
  const box=el('div',name);box.append(el('strong',val,name==='最终状态'?(r.status==='ready'?'positive':'hold'):''));metrics.append(box)
 }
 top.append(metrics,el('p',t.at.slice(11,16)+'　'+title(t.reason)+(t.changed?.length?'　·　'+list(t.changed):'')))
 if(r.status!=='ready')top.append(el('p',title(r.reason),'hold'))
 if(t.requirement_conflict?.length)top.append(el('p','请确认这些必需项　'+list(t.requirement_conflict),'hold'))
 if(t.window_changes?.length)top.append(el('p','两次观察之间有 '+t.window_changes.length+' 个变化时点，已纳入复核。','caption'))
 if(p.length){
  const papers=block('02　选卷依据')
  if(selected){
   const b=selected.breakdown
   papers.append(el('p',selected.question),el('p','偏好项　'+list(selected.bonus)+'　·　卷面得分 '+selected.score+'　（覆盖 '+b.coverage+'，偏好 +'+b.preference+'，冗余 '+b.redundancy+'，核验 '+b.verification+'）'))
  }
  const c=r.comparison
  if(c?.alternative)papers.append(el('p',c.margin?'比下一份不同的合格卷高 '+c.margin+' 分。偏好差 '+c.delta.preference+' 分，核验成本差 '+c.delta.verification+' 分。':'两份卷得分相同，按预先固定的字段顺序选择。','caption'))
  if(r.rubric?.items)papers.append(table(['考点','类型','缺项后果','候选计分'],r.rubric.items.map(i=>[false,i.label,i.kind==='required'?'必需':'偏好',i.missing==='veto'?'整包淘汰':'不加分',i.points+' 分'])))
  papers.append(el('small','按题目内容去重。先排除不合格的试卷，再比较覆盖、偏好和核验成本。'))
  details(papers,'查看 '+p.length+' 份试卷的区别',table(['考点','偏好','分值','判定'],p.map(z=>[z.selected,list(z.fields),list(z.bonus),z.eligible?z.score:'—',z.reason.split(',').map(title).join('、')])))
 }
 if(r.reference){
  const ref=block('03　参考值与最小交付预览')
  ref.append(table(['字段','初始样例','本次值','校验依据'],Object.entries(r.preview).map(([k,v])=>[!!r.baseline?.[k]&&r.baseline[k]!==v,field(k),r.baseline?.[k],v,r.reference[k]?'必需 · '+r.reference[k].proofs.flat().join(' / '):'有效偏好'])))
 }
 if(q.length){
  const packs=block('04　候选 Context 评分')
  const win=q.find(z=>z.selected)
  if(win)packs.append(el('p','入选包 '+win.score+' 分。'+win.matched.length+' 项必需条件每项 10 分，'+win.bonus.length+' 项偏好每项 2 分。'))
  packs.append(el('small','共 '+q.length+' 包，'+q.filter(z=>z.eligible).length+' 包合格。每包先检查全部内容，再裁剪到允许交付的范围。'))
  details(packs,'对比得分与淘汰原因',table(['候选包','缺少项','分值','判定'],q.map(z=>[z.selected,z.id.slice(0,9),list(z.missing),z.score,z.selected?'已入选':z.reason])))
 }
 $('result').append(el('div','策略 '+r.policy_version.slice(0,12)+'　·　耗时 '+r.elapsed_ms+' ms'+(r.exam_id?'　·　试卷记录 '+r.exam_id.slice(0,16):'')+(r.trace_id?'　·　追踪编号 '+r.trace_id:''),'muted'))
}
function preset(){
 const item=data.scenes.find(v=>v.id===$('scene').value)
 $('brief').value=item.variants.find(v=>v.id===$('variant').value).brief
}
function populate(){
 const item=data.scenes.find(v=>v.id===$('scene').value)
 $('variant').replaceChildren(...item.variants.map(v=>new Option(v.title,v.id)))
 $('variant').value='update';preset()
}
function clear(){
 $('result').replaceChildren();$('status').textContent='条件已更新，请重新运行。'
}
async function submit(e,examOnly=false){
 e?.preventDefault()
 const body={scene:$('scene').value,variant:$('variant').value,brief:$('brief').value,count:Number($('count').value),revoke_before_delivery:$('late').checked}
 const controls=[...$('controls').elements]
 controls.forEach(v=>v.disabled=true);$('result').replaceChildren();$('status').textContent='正在复核…'
 try{
  const res=await fetch(examOnly?'/api/r32/exam':'/api/r3/review',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(body),signal:AbortSignal.timeout(12000)})
  if(!res.ok)throw new Error()
  render(await res.json());$('status').textContent=examOnly?'已完成第一轮。候选方调用 0 次，未执行交付。':'回放完成，未产生业务发送。'
 }catch{$('status').textContent='回放未完成，请检查输入或重新选择角色。'}
 finally{controls.forEach(v=>v.disabled=false)}
}
try{
 const response=await fetch('/api/r3/catalog')
 if(!response.ok)throw new Error()
 data=await response.json()
 $('scope').textContent='合成回放　/　'+(data.tenant==='demo'?'示例商家':'北区商家')
 $('scene').replaceChildren(...data.scenes.map(v=>new Option(v.title,v.id)))
 $('scene').value='fitness';populate()
 $('scene').onchange=populate;$('variant').onchange=preset
 $('examOnly').onclick=e=>submit(e,true)
 $('controls').oninput=clear;$('controls').onsubmit=submit
 await submit()
}catch{$('status').textContent='请从入口重新选择内部评审身份。'}
