// Internal, synthetic-only shadow run. Scoring and field selection belong to the service.
import { $, badge, btn, check, esc, field, head, icon, name, opts, select } from './ui.js'

function readDraft() {
  return {
    scene: $('ctx-scene').value,
    variant: $('ctx-variant').value,
    brief: $('ctx-brief').value,
    count: $('ctx-count').value,
    revoke_before_delivery: $('ctx-revoke').checked,
  }
}

// Do not keep a previously approved result on screen while editing or retrying a request.
export function markDraft(ctx, target) {
  if (target?.id === 'ctx-brief') {
    resetReview(ctx)
    $('ctx-manual')?.remove()
    $('ctx-auto').textContent = '重新评测'
  }
  if (target?.closest('#ctx-manual')) {
    ctx.assignments[target.name] = target.value
    ctx.manual = true
    $('ctx-auto').textContent = '按原文自动重测'
    $('ctx-manual-mode').textContent = '人工条件已修改，待重测'
  }
  ctx.form = readDraft()
  if (!ctx.result && !ctx.error) return
  ctx.result = null
  ctx.error = ''
  $('ctx-preview').innerHTML = preview(ctx)
  $('ctx-review')?.remove()
}

export async function loadContext(state, api, action) {
  const ctx = (state.ctx ??= {})
  if ($('ctx-scene')) markDraft(ctx)
  ctx.error = ''
  try {
    if (!ctx.scenes) ctx.scenes = (await api('/context/catalog')).scenes
    const form = (ctx.form ??= {
      scene: 'fitness',
      variant: 'update',
      count: '50',
      revoke_before_delivery: false,
    })
    const scene = ctx.scenes.find((x) => x.id === form.scene)
    const variant = scene.variants.find((x) => x.id === form.variant)
    if (action === 'ctx-preset' || action === 'ctx-restore') resetReview(ctx)
    if (action === 'ctx-restore') {
      form.count = '50'
      form.revoke_before_delivery = false
    }
    if (action === 'ctx-preset' || action === 'ctx-restore' || !form.brief?.trim())
      form.brief = variant.brief || scene.brief
    const count = Number(form.count)
    if (!Number.isInteger(count) || count < 1 || count > 56)
      throw new Error('请将候选卷数设为 1 至 56 之间的整数。')
    const request = { ...form, count, brief: form.brief.trim() }
    ctx.manual = action === 'ctx-confirm'
    if (ctx.manual) {
      if (!Object.values(ctx.assignments).includes('required'))
        throw new Error('请至少选择一项必需条件。')
      request.brief = ''
      request.confirmed = ctx.assignments
    }
    const result = await api('/context/demo', request)
    if (ctx.manual && result.interpretation !== 'confirmed')
      throw new Error('人工核对条件未生效，请重试。')
    ctx.labels = result.labels
    ctx.assignments = Object.fromEntries(Object.keys(result.labels).map((key) => [
      key, ['forbidden', 'required', 'optional'].find((mode) => result[mode].includes(key)) || 'ignore',
    ]))
    ctx.section = result.papers.length ? 'papers' : 'facts'
    ctx.compare = null
    ctx.result = result
  } catch (error) {
    ctx.error = error.message
  }
}

function resetReview(ctx) {
  ctx.manual = false
  ctx.labels = null
  ctx.assignments = null
}

function manualReview({ labels, assignments, manual, result }) {
  if (!labels) return ''
  const options = [
    ['required', '必需'], ['optional', '偏好'], ['forbidden', '禁止'], ['ignore', '不使用'],
  ]
  const mode = result?.interpretation === 'confirmed'
    ? '本次按人工确认条件评测'
    : manual ? '人工条件待重测' : '当前按原文自动识别'
  return `<details class="panel pad" id="ctx-manual" ${manual ? 'open' : ''}>
    <summary>人工核对考点　<span id="ctx-manual-mode">${mode}</span></summary>
    <form data-submit="ctx-confirm">
      <p class="muted">仅用于合成演示。至少保留一项必需条件。人工重测只提交下方条件，不改变来源证据与授权。改写原文或切换场景、变体会清空人工设置。</p>
      <div class="ctx-assignments">${Object.entries(labels).map(([key, title]) =>
        `<label class="field">${esc(title)}<select name="${esc(key)}">${opts(options, assignments[key])}</select></label>`,
      ).join('')}</div>
      <div class="actions"><button type="submit" class="btn primary">按确认条件重测</button></div>
    </form>
  </details>`
}

function inputs({ form, scenes, manual }) {
  const scene = scenes.find((s) => s.id === form.scene)
  const choices = (items) => items.map(({ id, title }) => [id, title])
  return `<form id="ctx-input" data-submit="ctx-run" class="panel pad">
    <div class="ctx-filter">
      ${select('任务场景', 'ctx-scene', choices(scenes), form.scene)}
      ${select('场景变体', 'ctx-variant', choices(scene.variants), form.variant)}
      ${field('候选卷数', 'ctx-count', form.count, 'number', 'min="1" max="56" required')}
    </div>
    <div>
      <div class="row"><label for="ctx-brief">合成需求 · 切换场景或变体会加载对应示例</label>
        ${btn('ctx-restore', '恢复示例', 'reset', 'link')}</div>
      <textarea id="ctx-brief" rows="2" maxlength="500" autocomplete="off" spellcheck="false" placeholder="填写合成需求，留空使用当前示例">${esc(form.brief)}</textarea>
    </div>
    <div class="row">
      ${check('模拟交付前撤权', 'ctx-revoke', form.revoke_before_delivery)}
      <button type="submit" id="ctx-auto" class="btn primary">${icon('play', 16)}${manual ? '按原文自动重测' : '重新评测'}</button>
    </div>
  </form>`
}

const states = {
  ready: ['复核通过', 'green'],
  abstain: ['本次拒选', 'orange'],
  clarify: ['待澄清', 'orange'],
  blocked: ['已拦截', 'red'],
  unchanged: ['未触发', 'gray'],
}
const label = (result, key) => esc(result.labels[key] ?? key)
const namesRaw = (result, keys) => keys.map((k) => result.labels[k] ?? k).join('、')
const names = (result, keys) => esc(namesRaw(result, keys) || '无')
const displayValue = (key, value) =>
  key === 'minutes' && /^\d+$/.test(value) ? esc(value) + ' 分钟' : esc(value)

function preview({ result, error }) {
  const [title, color] = error
    ? ['未能完成', 'red']
    : states[result?.status] || ['待评测', 'gray']
  const approved = result?.status === 'ready'
  const content = approved
    ? `<dl id="ctx-delivery">${Object.entries(result.delivery)
        .map(([k, value]) => `<div><dt>${label(result, k)}</dt><dd>${displayValue(k, value)}</dd></div>`)
        .join('')}</dl>`
    : `<div class="ctx-none">${icon('lock', 20)}未生成可交付内容</div>`
  return `<div class="row"><h2>下游 Context 预览</h2>${badge(title, color)}</div>
    ${content}
    <p class="ctx-message ${error ? 'danger' : 'muted'}">${esc(error || result?.message || '输入已变更，请重新评测。')}</p>`
}

function intent(result) {
  const { required, optional, forbidden, trigger, at } = result
  const prior = result.previous_required || []
  const added = required.filter((k) => !prior.includes(k))
  const removed = prior.filter((k) => !required.includes(k))
  const delta = prior.length && (added.length || removed.length)
    ? `<div class="ctx-delta">与上次需求相比，${[
        added.length && '新增必需项 ' + names(result, added),
        removed.length && '不再必需 ' + names(result, removed),
      ].filter(Boolean).join('，')}。</div>`
    : ''
  const changes = result.facts
    .filter((f) => trigger.changed.includes(f.key) && f.before != null && f.value !== f.before)
    .map((f) => `<span class="ctx-change">${label(result, f.key)}
      <s>${displayValue(f.key, f.before)}</s>${icon('right', 13)}
      <b>${f.status === 'known' ? displayValue(f.key, f.value) : name(f.status)}</b></span>`)
    .join('')
  const pills = [
    ['必需', required, 'blue'],
    ['偏好', optional, 'gray'],
    ['禁止', forbidden, 'red'],
  ]
    .filter(([, keys]) => keys.length)
    .map(([title, keys, color]) =>
      `<span>${badge(title, color)} ${names(result, keys)}</span>`,
    )
    .join('')
  return `<div class="ctx-trigger">
    <div class="row">
      <div class="group"><span class="tile">${icon('signal')}</span><h2>${esc(trigger.action)}</h2>
        <span class="muted">${esc(trigger.source)}</span></div>
      <time class="num muted" datetime="${esc(at)}">快照　${esc(at.replace('T', ' '))}</time>
    </div>
    <p class="group">${esc(trigger.reason)}${changes}</p>${delta}
    ${pills ? `<div class="ctx-pills group">${pills}</div>` : ''}
  </div>`
}

// Keep field history and grading evidence out of the delivery surface.
function facts(result) {
  return `<div class="ctx-facts">
    ${result.facts.map((f) => {
      const changed = f.before != null && f.before !== f.value
      return `<div class="ctx-fact">
        <div><b>${esc(f.label)}</b>${result.reasons[f.key] ? `<small>${esc(result.reasons[f.key])}</small>` : ''}</div>
        <div class="ctx-value">${changed ? `<s>${displayValue(f.key, f.before)}</s>${icon('right', 14)}` : ''}
          <b>${displayValue(f.key, f.value)}</b>${badge(name(f.status), f.status === 'known' ? 'green' : 'orange')}</div>
        <div class="muted">${esc(f.source)}<small>${f.evidence.map(esc).join('、') || '无可用凭证'}</small></div>
      </div>`
    }).join('') || '<p>本次没有可用的观测记录。</p>'}
  </div>`
}

function candidate(result, item, isPaper) {
  const status = item.selected
    ? badge('入选', 'green', 'check')
    : item.eligible ? badge('备选', 'blue') : badge('未通过', 'orange')
  const body = isPaper
    ? `<p>${esc(item.question)}</p>`
    : `<p>${names(result, item.fields)}</p>`
  const reference = isPaper && item.selected && Object.keys(result.reference).length
    ? `<div class="ctx-answer"><small>参考答案</small>${Object.entries(result.reference)
        .map(([key, f]) => `<span>${label(result, key)}　<b>${displayValue(key, f.value)}</b></span>`)
        .join('')}</div>`
    : ''
  return `<article class="ctx-candidate${item.selected ? ' ctx-winner' : ''}">
    <div class="row"><div class="group"><h3>${esc(item.id)}</h3>${status}</div>
      <strong>${item.score == null ? '—' : esc(item.score) + ' 分'}</strong></div>
    ${body}
    <p class="${item.eligible ? 'muted' : 'danger'}">${esc(item.reason)}</p>${reference}
  </article>`
}

function comparison({ result, section, compare }) {
  const isPaper = section === 'papers'
  const list = result[section]
  if (!list.length) return `<p class="ctx-empty muted">${esc(result.message)}</p>`
  const primary = list.find((x) => x.selected) || list[0]
  const others = list.filter((x) => x !== primary)
  const secondary = others.find((x) => x.id === compare) || others[0]
  const compareControl = secondary
    ? `<label>对照${isPaper ? '试卷' : '内容包'}
       <select id="ctx-compare" class="inline">${opts(others.map((x) => [
         x.id, x.id + ' · ' + (x.eligible ? '备选' : '未通过') + ' · ' + namesRaw(result, x.fields),
       ]), secondary.id)}</select></label>`
    : ''
  return `<div class="ctx-compare">
    <div class="row">
      <p>${isPaper ? '直接按必需项组卷，其余候选供比较。增加到 50 份不保证效果提升。' : '按入选试卷核对内容，交付前再查整包授权。'}</p>
      ${compareControl}
    </div>
    <div class="${secondary ? 'pair' : 'grid'}">
      ${candidate(result, primary, isPaper)}
      ${secondary ? candidate(result, secondary, isPaper) : ''}
    </div>
    <small>优先选通过核验的高分候选，同分时优先选冗余少的。切换对照不影响入选结果。</small>
  </div>`
}

function review(ctx) {
  const { result, section } = ctx
  const actions = [
    ['facts', '快照与证据', ''],
    ['papers', '选试卷', result.papers.length],
    ['packages', '选内容包', result.packages.length],
  ].map(([k, text, count]) =>
    `<button type="button" data-act="ctx-section" data-id="${k}" aria-pressed="${section === k}">${text} ${count !== '' ? `<span>${count}</span>` : ''}</button>`,
  ).join('')
  return `<section class="panel" id="ctx-review">
    ${intent(result)}
    <div class="ctx-switch" role="group" aria-label="评审环节">${actions}</div>
    ${section === 'facts' ? facts(result) : comparison(ctx)}
    <div class="ctx-trace muted">评审编号　<span class="num">${esc(result.decision_id)}</span></div>
  </section>`
}

export function context({ ctx }) {
  const title = head('Context 选卷', 'Totem 内部评审 · 仅使用合成数据，不向用户发送内容。')
  if (!ctx.form)
    return title + `<div class="panel pad stack"><p class="danger">${esc(ctx.error)}</p>
      <div>${btn('ctx-run', '重新加载', 'reset')}</div></div>`
  return title + `<div class="ctx-layout">${inputs(ctx)}
      <section class="panel pad" id="ctx-preview" aria-live="polite">${preview(ctx)}</section>
    </div>` + manualReview(ctx) + (ctx.result ? review(ctx) : '')
}

export function changeContext(ctx, action, id) {
  if (!ctx.result) return
  if (action === 'ctx-section') {
    ctx.section = id
    ctx.compare = null
  } else ctx.compare = id
  $('ctx-review').outerHTML = review(ctx)
  const target = action === 'ctx-compare'
    ? $('ctx-compare')
    : document.querySelector('.ctx-switch [aria-pressed="true"]')
  target?.focus({ preventScroll: true })
}
