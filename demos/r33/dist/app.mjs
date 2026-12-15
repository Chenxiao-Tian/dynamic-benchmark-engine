import {icon as I} from './icons.mjs'
const $=k=>document.getElementById(k)
const pages={replay:['场景回放','flow'],lab:['组合选卷','layers'],review:['验收结果','activity']}
const events={base:'开始任务',update:'事实更正',switch:'目标切换',revoke:'撤销授权',expired:'证据到期',noise:'重复投递'}
const meta={breakfast:['早餐','dinner'],meeting:['会议','calendar'],ride:['打车','car'],fitness:['健身','gym'],shopping:['购物','bag']}
const param=new URLSearchParams(location.search)
const pick=(k,dict,d)=>Object.hasOwn(dict,param.get(k))?param.get(k):d
let page=pick('page',pages,'replay'),scene=pick('scene',meta,'fitness'),event=pick('event',events,'update'),late=param.get('late')==='1',many=param.get('n')==='50'
let cap=[1,2,3,4,5,7].includes(+param.get('cap'))?+param.get('cap'):4
let delta=param.has('delta')&&[0,4,6,9].includes(+param.get('delta'))?+param.get('delta'):6
let scenarios,lab
const value=(k,v)=>v+(k==='minutes'?' 分钟':'')
const span=(k)=>scenarios[scene].labels[k]
const tags=(t,a,blue='')=>'<div class="row"><small>'+t+'</small><div class="tags">'+(a.map(k=>'<b class="'+blue+'">'+span(k)+'</b>').join('')||'无')+'</div></div>'
const stats=(arr)=>'<div class="stats">'+arr.map(([v,t])=>'<div><b>'+(v??'—')+'</b><small>'+t+'</small></div>').join('')+'</div>'
const title=(t,s='')=>'<div class="boxhead"><h2>'+t+'</h2>'+s+'</div>'
const diff=(a,b)=>a.filter(k=>!b.includes(k))
const heading=(t,s)=>title(t,'<small>'+s+'</small>')
const opts=(k,n,arr,x,unit)=>'<label>'+n+'<select id="'+k+'">'+arr.map(v=>'<option value="'+v+'" '+(v===x?'selected':'')+'>'+v+' '+unit+'</option>').join('')+'</select></label>'
const check=(key,txt,checked)=>'<label><input type="checkbox" id="'+key+'" '+(checked?'checked':'')+'>'+txt+'</label>'
const counts={ready:'可预览',shadow:'可预览',blocked:'已拦截',unchanged:'未重复处理',abstain:'已暂停'}
const current=()=>page==='lab'?scene+'.'+cap+'.'+delta+'.'+Number(late):scene+'.'+event+'.'+(many?50:1)+'.'+Number(late)
function preview(r,order){
 const visible=Object.keys(r.preview).length,good=visible>0
 const why=r.status==='blocked'?'复核前收到撤权，先前的评分已不能用于交付。':r.status==='unchanged'?'同一请求已处理，沿用上次安排。':page==='lab'?'预算低于两项必需条件的核验成本。':event==='expired'?'原依据已过期，需先更新资料。':'授权已撤销，本次停止处理。'
 const link='<a class="userlink" href="./user.html?view='+current()+'" target="_blank" rel="noopener">'+I('phone',17)+'用户视图</a>'
 return '<section class="card">'+title('本次可用信息',link)+(good?'<dl class="fields">'+order.filter(k=>Object.hasOwn(r.preview,k)).map(k=>'<div><dt>'+span(k)+'</dt><dd>'+value(k,r.preview[k])+'</dd></div>').join('')+'</dl>':'<h3 class="warn">'+counts[r.status]+' · 0 项</h3><p>'+why+'</p>')+'</section>'
}
function replayView(){
 const src=scenarios[scene],n=many?50:1
 const row=src.rows[[event,n,+late].join('-')],base=src.rows['base-1-0']
 const changed=Object.keys(base.preview).find(k=>src.rows['update-1-0'].preview[k]!==base.preview[k])
 const labels={base:'建立首份试卷',update:span(changed)+'从 '+value(changed,base.preview[changed])+' 改为 '+value(changed,src.rows['update-1-0'].preview[changed]),switch:'任务目标改变，重新出卷',noise:'相同请求已处理',expired:'依据过期，暂停处理',revoke:'已撤回本次授权'}
 const detail={base:'先识别本次所需的信息，再核对来源和授权。',update:'目的没有变化。保留原考点，只更新发生变化的值和依据。',switch:'新要求取代了部分旧条件，选卷和候选内容都需要重新评估。',noise:'目的和事实均未改变，跳过重复计算。',expired:'原有信息已超出有效期，不能继续沿用。',revoke:'撤回优先于试卷和评分，不再启动候选处理。'}
 const status={start:'首次出卷',refresh:'更新依据',replan:'重组试卷',stop:'停止处理',skip:'无需重算'}
 const before=row.required.length?'<p>'+row.question+'</p>'+tags('必需',row.required,'blue')+tags('偏好',row.optional)+(event==='switch'?tags('移出必需',diff(base.required,row.required)):'')+stats([[row.generated,'实际出卷'],[row.admitted,'通过验卷'],[row.paperScore,'入选卷分数']])+'<p class="muted">先核对覆盖范围、禁项和证据，再考虑偏好及成本。只对通过的试卷排序。</p>':'<p>'+detail[event]+'本次没有生成新试卷。</p>'
 const packet=row.total?'<p>在同一份冻结试卷下，整包核对必需项、时效、凭证和使用范围。</p>'+stats([[row.total,'候选包'],[row.eligible,'合格包'],[row.packageScore,'入选包分数']])+'<p class="muted">每项必需 10 分、偏好 2 分。卷面分数和候选包分数各自独立。</p>':'<p>未发起候选比较，未向下游发送新内容。</p>'
 return '<div class="grid"><section class="card primary">'+heading(src.name+' · '+row.at,status[row.action])+'<h2>'+labels[event]+'</h2><p>'+detail[event]+'</p></section>'+preview(row,[...row.required,...row.optional])+'</div><div class="grid lower"><section class="card">'+heading('独立出卷与验卷',many?'最多 50 份':'动态单卷')+'<p class="note">'+row.brief+'</p><div class="lower">'+before+'</div></section><section class="card">'+heading('选择 Context','交付前再次复核')+packet+'<p class="note">'+(row.status==='blocked'?'复核时已撤权，模拟结果为空。':'试试切换「目标切换」，再勾选「复核前撤权」，观察必需项和用户视图。')+'</p></section></div>'
}
function labView(){
 const r=lab[current()],a=r.methods[0],x=r.methods[2],d=x.score-a.score
 const h=x.score===null?'预算不足，停止选卷':d>0?'联合核验使卷面净分提高 '+d+' 分':'三种方法的最高分相同'
 const note=x.score===null?'两项硬要求至少需要两个核验名额。':(d===0&&diff(x.optional,a.optional).length?'同分也可能选中不同的字段。':'')+'这里的联合价值是预设条件，实际用户收益仍待验证。'
 return '<div class="grid"><section class="card primary">'+heading(scenarios[scene].name,'独立预算实验')+'<h2>'+h+'</h2><p>'+r.description+'</p>'+tags('联合核验',r.optional.slice(0,2),'blue')+'</section>'+preview(r,[...r.required,...x.optional])+'</div><div class="grid"><section class="card">'+heading('比较选卷方式','同一预算')+'<table class="compact"><thead><tr><th>选卷方法</th><th>入选偏好</th><th>净分</th></tr></thead><tbody>'+r.methods.map((m,i)=>'<tr class="'+(i===2?'blue':'')+'"><td>'+m.name+'</td><td>'+(m.optional.map(span).join('、')||'无')+'</td><td>'+(m.score??'—')+'</td></tr>').join('')+'</tbody></table><p class="muted">'+note+'</p>'+tags('必需',r.required)+tags('禁用',r.forbidden)+'</section><section class="card">'+heading('选择 Context','按精确解回放')+stats([[r.total,'候选包'],[r.eligible,'合格包'],[Object.keys(r.preview).length,'复核后字段']])+'<p>每个字段消耗 1 个核验名额。两项联合考点同时入选才会加分。净分为必需与偏好价值加联合分，再扣除核验成本。</p><p class="note">保持预算为 4，把联合加分从 6 调至 0，再将预算降至 1。这里单独使用初始任务，不沿用场景回放中的更正。</p></section></div>'
}
function reviewView(){
 const table=(heads,rows)=>'<table><thead><tr>'+heads.map(h=>'<th>'+h+'</th>').join('')+'</tr></thead><tbody>'+rows.map(g=>'<tr>'+g.map(v=>'<td>'+v+'</td>').join('')+'</tr>').join('')+'</tbody></table>'
 return '<div class="grid lower"><section class="card primary">'+heading('新措辞严格通过 46 / 70','开放文本模拟')+'<p>在业务代码冻结后首次评分。覆盖五个已有场景，包含 40 条应答、25 条应澄清和 5 条应暂停的合成请求。</p>'+table(['同一批新题','R3.2','R3.3'],[['严格通过','33 / 70','46 / 70'],['应答且完整','14 / 40','18 / 40'],['需澄清时澄清','16 / 25','24 / 25'],['错误输出','15','5'],['禁项进入预览','3','2']])+'<p class="muted">这批请求没有真人双标，无法推断真实用户的成功率。</p></section><section class="card">'+heading('仍需明确确认','商家严格入口')+'<p>在开放文本模拟里，用户说“运动器材记录别打开”，预览仍出现了弹力带。真实接入前必须解决这类误判。</p><p class="note">将同一批请求交给严格入口，70 条未确认的请求均停在澄清阶段。供给调用 0 次，完成服务 0 次。</p><div class="lower">'+heading('固定任务回归','独立于语言评测')+'</div>'+stats([[120,'触发正确'],[247,'完整预览'],[113,'未输出']])+'<p class="muted">120 个时点对应 360 个候选池，其中 23 个无解、90 个应停止。单卷、多卷和直接筛选持平，默认保留动态单卷。</p></section></div><section class="card">'+heading('联合价值实验','仅验证预设目标')+'<p>240 组合成对照中，40 组预算不足，100 组在复核前撤权。余下 100 组有 44 组改变了预览，40 组提高预设净分，4 组为同分取舍。没有对外派发或真实业务回执。</p></section>'
}
function render(){
 const focus=document.activeElement?.id
 const list=(obj,fn)=>Object.entries(obj).map(([k,v])=>fn(k,v)).join('')
 $('title').textContent=pages[page][0]
 $('tabs').innerHTML=list(pages,(k,v)=>'<button id="tab-'+k+'" data-tab="'+k+'" aria-pressed="'+(k===page)+'">'+I(v[1],17)+v[0]+'</button>')
 $('scenes').innerHTML=page==='review'?'':list(meta,(k,v)=>'<button id="scene-'+k+'" data-scene="'+k+'" aria-pressed="'+(scene===k)+'">'+I(v[1],24)+'<span>'+v[0]+'<small>'+scenarios[k].rows['base-1-0'].at+'</small></span></button>')
 $('controls').innerHTML=page==='review'?'':'<div class="bar">'+(page==='replay'?'<div class="mode">'+list(events,(k,v)=>'<button id="ev-'+k+'" data-ev="'+k+'" aria-pressed="'+(k===event)+'">'+v+'</button>')+'</div>'+check('many','最多 50 份卷',many):'<div class="tools labopts">'+opts('cap','核验预算',[1,2,3,4,5,7],cap,'项')+opts('delta','联合加分',[0,4,6,9],delta,'分')+'</div>')+check('late','复核前撤权',late)+'</div>'
 $('content').innerHTML=page==='review'?reviewView():page==='replay'?replayView():labView()
 if(focus)$(focus)?.focus({preventScroll:true})
 const url=new URL(location.href)
 url.search=new URLSearchParams({page,scene,event,n:many?50:1,late:+late,cap,delta})
 history.replaceState(null,'',url)
}
function theme(light){document.documentElement.classList.toggle('light',light);$('theme').innerHTML=I(light?'moon':'sun',19)}
theme(false)
$('theme').onclick=()=>theme(!document.documentElement.classList.contains('light'))
async function read(name){const r=await fetch('./'+name+'.json');if(!r.ok)throw Error();return r.json()}
try{
 [scenarios,lab]=await Promise.all([read('scenario'),read('lab')])
 render()
 document.addEventListener('click',e=>{
  const b=e.target.closest('button');if(!b)return
  if(b.dataset.tab)page=b.dataset.tab
  else if(b.dataset.scene)scene=b.dataset.scene
  else if(b.dataset.ev)event=b.dataset.ev
  else if(b.id==='clear'){scene='fitness';event='update';late=false;cap=4;delta=6;many=false;page=page==='review'?'replay':page}
  else return
  render()
 })
 $('controls').onchange=e=>{const t=e.target;if(t.id==='late')late=t.checked;if(t.id==='many')many=t.checked;if(t.id==='cap')cap=+t.value;if(t.id==='delta')delta=+t.value;render()}
}catch{$('content').textContent='场景数据暂时无法加载，请刷新页面重试。'}
