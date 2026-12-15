import {
  $,
  esc,
  showTime,
  name,
  human,
  btn,
  link,
  badge,
  status,
  pass,
  head,
  panel,
  empty,
  banner,
  code,
  detail,
  meta,
  table,
  tr,
  field,
  area,
  check,
  reference,
  channel,
  modal,
} from './ui.js'

export function studio({ data, scenario: s, bundle: b, release: r }) {
  const rows = table(
    ['可见时间', '来源 / 身份', '原始记录', '版本', ''],
    s.observations.map((o, i) =>
      tr([
        showTime(o.available_at),
        `<b>${esc(o.source)}</b><br><small>${esc(o.actor)}</small>`,
        `<div class="wrap" style="min-width:135px;max-width:360px">${esc(o.text)}</div><small class="num">${esc(o.id)} / ${esc(o.event_id)}</small>`,
        'v' + human(o.revision),
        `<div class="group">${btn('edit-event', '编辑', '', 'link', i)}${btn('remove-event', '移除', '', 'link danger', i)}</div>`,
      ]),
    ),
  )
  const selectComponents = data.components
    .map((c, i) => check(esc(c.title || c.id), 'comp-' + i))
    .join('')
  const form = `<div class="block stack">
    ${meta([
      ['场景 ID', esc(s.id)],
      ['实体', esc(s.entity)],
      ['提问', esc(s.question)],
      ['目标字段', s.fields.map(esc).join('、')],
      ['主体 / 接收人', esc(s.principal) + ' / ' + esc(s.recipient)],
      ['用途', esc(s.purpose)],
      ['检查点', s.fixed.map(showTime).join(' · ')],
      ['启用组件', s.components.map(esc).join('、') || '原始配方'],
    ])}
    ${btn('edit-scene', '编辑场景与权限', 'edit')}
    </div><div class="block stack"><h3>组合事件</h3><small>按依赖顺序在时间线末尾追加事件，编译器会检查组件约束。</small>
    <div class="checkgrid">${selectComponents}</div>${btn('compose', '应用组件', 'plus')}${detail('查看组件契约', data.components)}</div>`
  const result = `<div class="block stack">${meta([
    ['观测数量', human(s.observations.length)],
    ['已通过验证', human(b.quality.validated) + ' / ' + human(b.quality.generated)],
    ['旧验证失效', human(b.invalidations?.length)],
    [
      '固定 / 动态',
      human(b.tasks.filter((t) => t.channel === 'fixed').length) +
        ' / ' +
        human(b.tasks.filter((t) => t.trigger).length),
    ],
  ])}
    ${b.rebuild_equal ? banner('增量重算与全量重建结果一致', 'green') : ''}${b.invalidations?.length ? detail('查看失效记录', b.invalidations) : ''}
    ${btn('tasks', '查看生成试题', 'tasks')}</div>`
  return (
    head(
      '场景工坊',
      `${esc(s.title)} · ${r ? status(r.status) : badge('预览中', 'blue')} · UTC+08:00`,
      btn('new-scene', '新建场景', 'plus') +
        btn('save-scene', '保存场景') +
        btn('validate', '生成并验证', 'check', 'btn primary'),
    ) +
    `<div class="editor"><div class="stack">${panel('事件序列', rows + `<div class="block actions">${btn('edit-json', '编辑完整 JSON') + btn('new-event', '插入观测', 'plus')}</div>`, btn('new-correction', '插入更正', 'plus', 'btn tiny'))}
    ${panel('编译与验证结果', result, link('time', '预览环境'))}</div>${panel('场景配置', form, badge(esc(s.family), 'gray'))}</div>`
  )
}

export const asDate = (t) => t?.slice(0, 19) || ''
export const fromDate = (t) => (t ? (t.length === 16 ? t + ':00' : t) + '+08:00' : null)
export function editEvent(s, index, correction = false) {
  const last = s.observations.at(-1)
  const ref = s.observations[index]
  const at = last?.available_at || s.fixed[0]
  const uid = crypto.randomUUID().slice(0, 8)
  const fieldKey = s.fields.at(-1)
  const o = ref || {
    id: 'd' + uid,
    event_id: 'e' + uid,
    entity: s.entity,
    actor: 'organizer',
    source: 'organizer',
    kind: 'message',
    revision: Math.max(0, ...s.observations.map((o) => o.revision)) + 1,
    occurred_at: at,
    observed_at: at,
    available_at: at,
    valid_from: at,
    valid_to: null,
    access: ['*'],
    text: correction ? '更正 ' + fieldKey + '=' : '',
  }
  modal(
    ref ? '编辑观测' : correction ? '插入更正' : '插入观测',
    `<div class="pair">${field('投递 ID', 'obs-id', o.id) + field('证据 ID', 'obs-event_id', o.event_id) + field('实体', 'obs-entity', o.entity) + field('记录类型', 'obs-kind', o.kind) + field('来源', 'obs-source', o.source) + field('认证身份', 'obs-actor', o.actor) + field('版本', 'obs-revision', o.revision, 'number', 'min="0"') + field('权限 · 逗号分隔', 'obs-access', o.access.join(','))}</div>
    ${area('原始内容', 'obs-text', o.text, 2)}<small>时间均采用 UTC+08:00。新增记录修改发生时间时，将同步到送达、可见与生效时间，之后可单独调整。</small>
    <div class="pair">${Object.entries({
      occurred_at: '发生',
      observed_at: '送达',
      available_at: '可见',
      valid_from: '生效',
      valid_to: '失效（可选）',
    })
      .map(([k, l]) => field(l, 'obs-' + k, asDate(o[k]), 'datetime-local', 'step="1"'))
      .join('')}</div>`,
    'apply-event',
    '应用并预览',
  )
  if (!ref)
    $('obs-occurred_at').onchange = (e) =>
      ['observed_at', 'available_at', 'valid_from'].forEach(
        (k) => ($('obs-' + k).value = e.target.value),
      )
}
export function readEvent() {
  const data = {}
  for (const el of document.querySelectorAll('#popup [id^=obs-]')) {
    const k = el.id.slice(4)
    data[k] =
      el.type === 'datetime-local'
        ? fromDate(el.value)
        : k === 'revision'
          ? Number(el.value)
          : k === 'access'
            ? el.value.split(',').map((v) => v.trim())
            : el.value.trim()
  }
  return data
}
export function editScene(s) {
  modal(
    '编辑场景与权限',
    field('场景名称', 'scene-title', s.title) +
      area('公开问题', 'scene-question', s.question, 2) +
      `<div class="pair">${Object.entries({
        principal: '主体',
        recipient: '接收人',
        purpose: '目的',
        seed: '种子',
      })
        .map(([k, l]) => field(l, 'scene-' + k, s[k], k === 'seed' ? 'number' : 'text'))
        .join('')}</div>` +
      field('目标字段 · 逗号分隔', 'scene-fields', s.fields.join(',')) +
      area('固定检查点 · 每行一个带时区的时间戳', 'scene-fixed', s.fixed.join('\n'), 5),
    'apply-scene',
    '应用并预览',
  )
}
export function readScene(s) {
  const data = structuredClone(s)
  for (const el of document.querySelectorAll('#popup [id^=scene-]')) {
    const k = el.id.slice(6)
    data[k] =
      k === 'seed'
        ? Number(el.value)
        : ['fields', 'fixed'].includes(k)
          ? el.value
              .split(/[,\n]/)
              .map((v) => v.trim())
              .filter(Boolean)
          : el.value.trim()
  }
  return data
}

export function timeline({ scenario: s, bundle: b, tick, view }) {
  const rows = b.changes.map((c) => ({
    ...c,
    raw: s.observations.find((o) => o.id === c.delivery),
  }))
  for (const o of s.observations)
    if (!rows.find((c) => c.delivery === o.id))
      rows.push({ delivery: o.id, at: o.available_at, kind: o.kind, raw: o })
  rows.sort((a, b) => a.at.localeCompare(b.at))
  const selected = rows.find((o) => o.delivery === tick) || rows[0]
  const events = rows
    .map(
      (
        c,
      ) => `<button class="event ${c === selected ? 'selected' : ''}" data-act="tick" data-id="${esc(c.delivery)}" data-at="${esc(c.at)}"><time>${showTime(c.at)}</time>
    <i class="dot" style="background:${c.positive ? '#3a60ef' : '#a0acc1'}"></i><span><b>${name(c.kind)} · ${esc(c.raw?.source || '计时器')}</b><span class="wrap">${esc(c.raw?.text || c.rationale)}</span></span></button>`,
    )
    .join('')
  const c = selected,
    o = c?.raw
  const summary = c
    ? `<div class="block stack">${o ? `<blockquote>${esc(o.text)}</blockquote>` : ''}
    ${meta([
      ['触发投递', esc(c.delivery)],
      ['受影响字段', c.fields?.map(esc).join('、') || '—'],
      ['判定理由', esc(c.rationale)],
      ...(o
        ? [
            ['来源与身份', esc(o.source) + ' / ' + esc(o.actor) + ' · v' + human(o.revision)],
            ['访问范围', o.access.map(esc).join(', ')],
            ['版本证据', esc(o.event_id)],
            ['有效区间', esc(o.valid_from) + ' → ' + esc(o.valid_to || '未设期限')],
          ]
        : []),
    ])}
    ${c.before ? `<div class="pair"><div><small>检测前</small>${code(c.before)}</div><div><small>检测后</small>${code(c.after)}</div></div>` : ''}
    ${detail('原始投递与检测详情', c)}</div>`
    : empty('没有记录')
  const at = view?.at || c?.at || s.fixed[0],
    v = view?.valid_at || at
  const controls = `<div class="block stack"><div class="pair">${field('知识截止 · knowledge_as_of', 'k-at', asDate(at), 'datetime-local', 'step="1"') + field('查询有效时点 · valid_at', 'v-at', asDate(v), 'datetime-local', 'step="1"')}</div>
  ${btn('query-view', '查询授权视图', 'time')}</div>`
  const visible = view
    ? `<div class="block stack"><div class="row"><h3>考生可见观测</h3>${badge(human(view.observations.length) + ' 条', 'blue')}</div>${view.observations.map((e) => `<div class="wrap"><span class="num">${esc(e.event_id)} · </span> ${esc(e.text)}</div>`).join('') || '<small>无可见材料</small>'}${detail('考生可见原文与元数据', view.observations)}</div><div class="block">${badge('评审专用', 'purple', 'lock')}　独立参考</div>${reference(view.reference)}`
    : ''
  return (
    head(
      '环境时间线',
      `${esc(s.title)} · UTC+08:00 · ${[s.principal, s.recipient, s.purpose].map(esc).join(' / ')}`,
      btn('studio', '编辑事件', 'edit') + btn('tasks', '查看命题', 'tasks', 'btn primary'),
    ) +
    `<div class="split">${panel('投递与定时事件', `<div class="timeline">${events}</div>`, badge(rows.length + ' 条'))}
    <div class="stack">${panel('事件证据', summary, c ? badge(name(c.kind), c.positive ? 'blue' : 'gray') : '') + panel('双时态查询', controls + visible)}</div></div>`
  )
}

export function tasks({ bundle: b, release: r, taskId }) {
  const t = b.tasks.find((t) => t.id === taskId) || b.tasks.find((t) => t.trigger) || b.tasks[0]
  const rows = `<div class="timeline">${b.tasks.map((x) => `<button class="event ${x === t ? 'selected' : ''}" data-act="item" data-id="${esc(x.id)}"><time>${showTime(x.at)}</time><i class="dot" style="background:${x.trigger ? '#395bec' : '#a0acc1'}"></i><span><b>${esc(x.capability)}</b><span class="wrap">${channel(x.channel)} ${status(x.status)}</span></span></button>`).join('')}</div>`
  const checks = t ? Object.entries(t.validation.checks) : []
  const evidence = t?.trigger
  const body = t
    ? `<div class="block stack"><blockquote>${esc(t.question)}</blockquote>
    ${meta([
      ['试题 ID', `<span class="num">${esc(t.id)}</span>`],
      ['生成原因', esc(t.rationale)],
      ['目标能力', esc(t.capability)],
      ['拟检出的错误', esc(t.failure_mode)],
      ['知识截止', esc(t.at)],
      ['有效时点', esc(t.valid_at)],
      ['去重结果', esc(t.deduplication)],
      ['证据依赖', t.dependencies.map(esc).join(' · ') || '—'],
    ])}
    ${
      evidence
        ? `<div class="row"><b>${name(evidence.kind)} · ${evidence.evidence.map(esc).join('、')}</b>${link('origin', '回溯触发事件', evidence.delivery)}</div>
    <div class="pair"><div><small>变化前</small>${code(evidence.before)}</div><div><small>变化后</small>${code(evidence.after)}</div></div>`
        : ''
    }</div>
    <div class="block row"><b>独立参考</b>${badge('评审专用', 'purple', 'lock')}</div>${reference(t.reference)}
    <div class="block stack"><div class="row"><h3>发布前验证 · ${checks.filter(([, v]) => v === true).length} / ${checks.length}</h3>${btn('review', '记录复核意见', '', 'btn tiny', t.id)}</div>
    <div class="checkgrid">${checks.map(([k, v]) => `<span>${pass(v)} <small>${esc(k)}</small></span>`).join('')}</div>${detail('命题、验证与生命周期记录', t)}</div>`
    : empty('当前无可用候选题')
  return (
    head(
      '动态命题',
      `${name(b.strategy)} · ${b.detector ? '检测已启用' : '检测已关闭'} · 已验证 ${b.quality.validated} / ${b.tasks.length} 题`,
      btn('lab', '调整策略', 'align') +
        (r
          ? btn('launch', '启动评测', 'play', 'btn primary')
          : btn('publish', '发布试卷', 'check', 'btn primary')),
    ) +
    `<div class="split"><div class="stack">${panel('候选试题', rows, badge(b.tasks.length + ' 题', 'blue')) + panel('未命题原因', `<div class="block">${Object.keys(b.losses).length ? meta(Object.entries(b.losses).map(([k, v]) => [esc(k), name(v)])) : '本轮无剔除'}</div>`)}</div>
    ${panel('命题详情', body, t ? status(t.status) : '')}</div>`
  )
}
