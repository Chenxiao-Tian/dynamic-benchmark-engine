// Only the server's aggregate projection is available in this workspace.
const $ = id => document.getElementById(id)
const esc = value => String(value ?? '—').replace(/[&<>"']/g, c => ({
  '&':'&amp;', '<':'&lt;', '>':'&gt;', '"':'&quot;', "'":'&#39;',
})[c])
const tag = version => version === 'default' ? '初始配置' : version.slice(0, 9)
const status = {draft:'草稿', requested:'待审批', approved:'生效中', superseded:'历史版本'}
const tone = {draft:'tag', requested:'pending', approved:'good', superseded:'tag'}
const role = {operator:'商家运营', approver:'发布审批'}
const play = '<svg width="16" height="16" viewBox="0 0 16 16" aria-hidden="true"><path d="M4 2L14 8 4 14Z" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linejoin="round"/></svg>'
const startGraphic = `<svg width="173" height="94" viewBox="0 0 173 94" fill="none" aria-hidden="true">
  <ellipse cx="86" cy="87" rx="80" ry="6" fill="#e9effd"/>
  <g transform="rotate(-8 55 44)"><rect x="23" y="10" width="68" height="72" rx="7" fill="#f5f8ff" stroke="#afc1ef"/>
  <path d="M34 25h27M34 35h44M34 45h31" stroke="#a6bbe6" stroke-width="4" stroke-linecap="round"/>
  <path d="M34 64h32" stroke="#7791d1" stroke-width="6" stroke-linecap="round"/></g>
  <rect x="79" y="5" width="72" height="78" rx="8" fill="white" stroke="#92adf3"/>
  <path d="M92 21h26M92 31h44" stroke="#cddaff" stroke-width="4" stroke-linecap="round"/>
  <path d="M96 67V52M108 67V42M120 67V56M132 67V47" stroke="#5979ef" stroke-width="7" stroke-linecap="round"/>
  <circle cx="77" cy="58" r="16" fill="#385be0" stroke="white" stroke-width="3"/>
  <path d="M74 52l9 6-9 6z" fill="white"/></svg>`
let data, selected, busy = false
const operator = () => data.role === 'operator'
const checked = () => [...document.querySelectorAll('#fields input:checked')].map(e => e.value)
const same = (a,b) => a.length === b.length && a.every(key => b.includes(key))
const activeFields = version => data.policies.find(p => p.version === version)?.allowed ?? Object.keys(data.labels)
const stale = () => ['draft','requested'].includes(selected.status) && selected.base_version !== data.active
const changed = () => !same(checked(), selected.allowed)
const option = (id, title, current) =>
  `<option value="${esc(id)}" ${id === current ? 'selected' : ''}>${esc(title)}</option>`
const action = (id, title, style='primary', disabled=false) =>
  `<button id="${id}" class="${style}" ${disabled ? 'disabled' : ''}>${title}</button>`

function configuration() {
  const versions = data.policies.map(item =>
    option(item.version, tag(item.version) + ' · ' + status[item.status] + (item.rollback_of ? ' · 回滚' : ''), selected.version))
  if (data.active === 'default') versions.push(option('default', '初始配置 · 生效中', selected.version))
  return `<section id="config" aria-labelledby="cfg-title">
    <div class="row"><h2 id="cfg-title">场景配置</h2><span class="${tone[selected.status]}">${status[selected.status]}</span></div>
    <label class="field-title" for="version">配置版本</label>
    <select id="version">${versions.join('')}</select>
    <div class="split">允许用途<b>${esc(data.purpose_name)}　·　${esc(data.purpose)}</b></div>
    <fieldset id="fields" ${operator() ? '' : 'disabled'}>
      <legend><span class="row">允许使用的字段 <span id="capacity"></span></span></legend>
      <div class="checks">${Object.entries(data.labels).map(([k,v]) =>
        `<label><input type="checkbox" value="${esc(k)}" ${selected.allowed.includes(k)? 'checked' : ''}>${esc(v)}</label>`
      ).join('')}</div>
    </fieldset>
    <p id="hint"></p>
    <div class="actions" id="actions"></div>
  </section>`
}

function comparison() {
  return `<section id="contrast" aria-labelledby="test-title">
    <div class="row"><h2 id="test-title">合成试跑对照</h2><span class="tag">每版 ${data.variants.length * 2} 例</span></div>
    <p>以下情形各运行两次，分别模拟常规复核和复核前撤权。</p>
    <div class="variant-list">${data.variants.map(v => `<span>${esc(v)}</span>`).join('')}</div>
    <div id="report"></div>
  </section>`
}

function diff(base, trial) {
  const delta = (list, other) => list.filter(k => !other.includes(k)).map(k => data.labels[k]).join('、')
  const add = delta(trial,base), remove = delta(base,trial)
  return [add && '新增 ' + add, remove && '移除 ' + remove].filter(Boolean).join('　') || '字段范围相同'
}

function report({control:a, candidate:b, base_version:base}) {
  const percent = z => Math.round(z.complete / z.n * 1000) / 10
  const bar = (label,z) => `<span>${label}</span><meter aria-label="${label}完整率" value="${z.complete}" max="${z.n}"></meter><b>${percent(z)}%</b>`
  const counts = [
    ['完整预览', z => z.complete], ['缺项', z => z.missing], ['拒选', z => z.counts.abstain],
    ['待澄清', z => z.counts.clarify], ['拦截', z => z.counts.blocked], ['未触发', z => z.counts.unchanged],
    ['单例均耗时 (ms)', z => z.mean_ms], ['业务未评', z => z.unassessed],
  ]
  const row = ([title,get]) => {
    const left = get(a), right = get(b), delta = Math.round((right-left)*100)/100
    return `<tr><th scope="row">${title}</th><td>${esc(left)}</td><td>${esc(right)}</td>
      <td>${delta > 0 ? '+' : ''}${delta}</td></tr>`
  }
  const worse = b.complete < a.complete ? '完整预览减少，请检查移除的字段是否影响服务。' : ''
  return `<div class="delta"><b>相对${esc(tag(base))}</b>${esc(diff(activeFields(base),selected.allowed))}</div>
    <div class="bars">${bar('基准完整率',a)}${bar('所选完整率',b)}</div>
    <table aria-label="两版合成试跑指标"><thead><tr><th>指标</th><th>基准 (${a.n})</th><th>所选 (${b.n})</th><th>变化</th></tr></thead>
      <tbody>${counts.map(row).join('')}</tbody></table>
    <p class="insight">${worse}拦截包含撤权保护。拒选表示没有可用结果，待澄清表示条件尚未确认。</p>
    <small>完整率按全部合成样例计算。预览不执行服务，业务结果均未评。</small>`
}

function sync() {
  const fields = checked(), draft = selected.status === 'draft', waiting = selected.status === 'requested'
  const dirty = changed(), trial = !dirty && selected.trial
  $('capacity').textContent = fields.length + ' / ' + Object.keys(data.labels).length
  let hint = '字段范围只限定上限，实际使用仍需用户授权。'
  let primary = '', secondary = ''
  if (operator()) {
    if (!fields.length) hint = '请至少保留一个字段。'
    else if (dirty) hint = '修改后将另存为草稿，不影响当前生效版本。'
    else if (stale()) hint = '基准已变更，请另存新草稿后重新试跑。'
    else if (waiting) hint = '申请已提交，等待独立审批。'
    else if (selected.rollback_of) hint = '回滚仅复制字段范围，撤销或已过期的授权仍然失效。'
    if (!dirty && !stale() && draft && trial) {
      primary = action('request', selected.rollback_of ? '申请回滚' : '申请变更')
    } else if (!dirty && !stale() && waiting) {
      primary = action('reload','刷新审批状态','')
    } else if (!dirty && selected.status === 'superseded') {
      primary = action('rollback', '创建回滚草稿')
    } else {
      const reuse = !dirty && draft && !stale()
      if (!reuse) secondary = action('save','保存草稿','',!fields.length)
      primary = action('run', play + (reuse ? '开始试跑' : '保存并试跑'),'primary',!fields.length)
    }
  } else {
    hint = stale() ? '基准已变更，此申请已失效。' : '仅可审批由其他人提交且已完成试跑的申请。'
    primary = waiting && trial && !stale() ? action('approve','批准此版本') : action('reload','刷新申请','')
  }
  $('hint').textContent = hint
  $('actions').innerHTML = secondary + primary
  const empty = operator() ? '等待试跑' : '此版本暂无试跑结果'
  const instructions = operator() ? '选择字段后开始试跑，在这里查看两个版本的完整率、失败分类和耗时差异。' : '选择已提交审批的版本，查看配置变化和合成试跑对照。'
  $('report').innerHTML = trial ? report(trial) :
    `<div class="empty">${startGraphic}<strong>${empty}</strong><p>${instructions}</p></div>`
}

function live() {
  const s = data.summary
  let body
  if (s.suppressed || !s.n) {
    const text = s.suppressed ? '样本不足 5 条，已隐藏整组指标。' :
      s.n === 0 ? '当前版本有 0 条任务记录。隔离试跑单独统计。' : '暂时未取得统计数据。'
    body = `<p class="empty-line">${text}</p>`
  } else {
    const metrics = [['任务修订',s.n], ['可预览',s.counts.ready], ['拒选',s.counts.abstain],
      ['待澄清',s.counts.clarify], ['平均耗时 (ms)',s.mean_ms], ['业务未评',s.unassessed]]
    body = `<div class="metrics">${metrics.map(([name,val]) =>
      `<span>${name}<b>${esc(val)}</b></span>`).join('')}</div><p>仅计入本租户当前生效版本的任务修订。可预览不代表业务已执行。</p>`
  }
  return `<section id="live" aria-labelledby="live-title">
    <div class="row"><h2 id="live-title">生效版本汇总</h2><span class="good">${esc(tag(data.active))}</span></div>${body}</section>`
}

function render(version) {
  const pending = !operator() && data.policies.find(p => p.status === 'requested' && p.base_version === data.active)
  selected = data.policies.find(p => p.version === version) || pending || data.policies[0] ||
    {version:'default', allowed:Object.keys(data.labels), status:'approved'}
  if (version === 'default' && data.active === 'default')
    selected = {version:'default', allowed:Object.keys(data.labels), status:'approved'}
  $('who').textContent = data.tenant + '　·　' + role[data.role]
  $('scene').innerHTML = Object.entries(data.scenes).map(([id,name]) => option(id,name,data.scene)).join('')
  $('content').innerHTML = configuration() + comparison() + live()
  sync()
}

function notice(text,kind='normal',retry) {
  const box = $('notice')
  box.dataset.kind = kind
  box.textContent = text
  if (kind === 'running') {
    const progress = document.createElement('progress')
    progress.setAttribute('aria-label',text)
    box.append(progress)
  }
  if (retry) {
    const button = document.createElement('button')
    button.textContent = '重试'
    button.onclick = retry
    box.append(button)
  }
}

async function api(scene, path='', body) {
  const options = {signal:AbortSignal.timeout(15000), cache:'no-store'}
  if (body) Object.assign(options, {method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(body)})
  const response = await fetch('/api/r3/merchant/' + encodeURIComponent(scene) + path,options)
  if (!response.ok) throw new Error(String(response.status))
  return response.json()
}

async function perform(job) {
  if (busy) return
  busy = true
  $('scene').disabled = true
  $('content').inert = true
  $('content').setAttribute('aria-busy','true')
  notice('正在读取配置…','running')
  let focus
  try {
    if (job.save) {
      notice('正在保存独立草稿…','running')
      const draft = await api(job.scene,'/draft',job.save)
      job.version = draft.version
      delete job.save
    }
    if (job.op) {
      notice(job.op === 'trial' ? '正在比较两版配置，每版运行 12 例…' : '正在核对版本状态…','running')
      const result = await api(job.scene,'/'+job.op,{version:job.version,...(job.token ? {token:job.token} : {})})
      job.version = result.version
      delete job.op
    }
    data = await api(job.scene)
    render(job.version)
    notice(job.message || '')
    focus = job.message && $('actions').querySelector('button:last-child')
  } catch (error) {
    const codes = {
      403:'当前身份无权操作，请返回入口选择商家运营或发布审批。',
      404:'版本已不可用，请刷新配置。',
      409:'版本状态已变化、试跑尚未完成或不符合独立审批要求，请刷新配置。',
      422:'请检查场景、用途和字段范围。',
    }
    const message = error.name === 'TimeoutError' ? '请求超时，请重试以核对最新状态。' :
      codes[error.message] || '服务暂时不可用，请重试。'
    if (error.message === '403' || job.scene !== data?.scene) {
      $('content').replaceChildren()
      $('who').textContent = ''
    }
    if ($('report')) $('report').replaceChildren()
    const refresh = ['404','409','422'].includes(error.message)
    notice(message,'error',() => perform(refresh ? {scene:job.scene} : job))
    focus = $('notice').querySelector('button')
  } finally {
    busy = false
    $('scene').disabled = !data
    $('content').inert = false
    $('content').setAttribute('aria-busy','false')
    if (focus) focus.focus({preventScroll:true})
  }
}

function confirmJob(job, text) {
  const dialog = $('confirm')
  $('dialog-title').textContent = data.scenes[data.scene] + ' · ' + tag(job.version)
  $('dialog-text').textContent = text
  dialog.returnValue = ''
  dialog.onclose = () => { if (dialog.returnValue === 'ok') perform(job) }
  dialog.showModal()
}

$('scene').onchange = () => perform({scene:$('scene').value})
$('content').onchange = e => {
  notice('')
  if (e.target.id === 'version') {
    render(e.target.value)
    $('version').focus()
  } else if (e.target.matches('#fields input')) sync()
}
$('content').onclick = e => {
  const id = e.target.closest('button')?.id
  if (!id || busy) return
  const job = {scene:data.scene,version:selected.version}
  if (id === 'reload') return perform(job)
  if (id === 'save' || id === 'run') {
    if (id === 'save' || changed() || selected.status !== 'draft' || stale())
      job.save = {purpose:data.purpose,allowed:checked(),token:crypto.randomUUID()}
    if (id === 'run') Object.assign(job,{op:'trial',token:crypto.randomUUID()})
    job.message = job.op ? '两版试跑已完成，请核对差异后再申请变更。' : '草稿已保存，当前生效版本保持不变。'
    return perform(job)
  }
  if (id === 'rollback') return confirmJob({...job,op:id,token:crypto.randomUUID(),message:'已复制历史配置，请重新试跑。'},
    '只复制历史字段配置。撤权和到期记录会保留，仍需试跑和独立审批。')
  if (id === 'request') return confirmJob({...job,op:id,message:'申请已提交，等待独立审批。'},
    '确认已核对差异，并提交此版本供独立审批？审批前不会影响当前配置。')
  if (id === 'approve') return confirmJob({...job,op:id,message:'新版本已在本地生效。'},
    '批准后将替换本地生效版本，原有授权范围与有效期不变。')
}
perform({scene:'fitness'})
