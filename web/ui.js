// All untrusted observations and identifiers cross the HTML boundary via esc().
const paths = {
  home: 'M3 3h7v7H3zM14 3h7v7h-7zM14 14h7v7h-7zM3 14h7v7H3z',
  context: 'M3 5h18l-7 8v6l-4 2v-8z',
  studio: 'm2 7 10-5 10 5-10 5zM2 12l10 5 10-5M2 17l10 5 10-5',
  time: 'M3 12a9 9 0 1 0 3-6L3 9m0-6v6h6M12 7v5l3 2',
  tasks: 'M5 3h14v18H5zM9 7h6M9 11h6M9 15h2m3 2 2 2 5-6',
  run: 'M3 4h18v16H3zM7 9l3 3-3 3m6 0h4',
  lab: 'M9 3h6M10 3v6L4 19q-1 2 2 2h12q3 0 2-2L14 9V3M8 14h8',
  quality: 'm12 2 8 3v6q0 7-8 11-8-4-8-11V5zM8 12l3 3 5-6',
  audit: 'M3 7V4h18v3zM5 7v13h14V7M10 11h4',
  db: 'M3 6c0-5 18-5 18 0S3 11 3 6v12c0 5 18 5 18 0V6M3 12c0 5 18 5 18 0',
  signal: 'M2 12h5l3-9 4 18 3-9h5',
  goal: 'M12 3a9 9 0 1 1-9 9 9 9 0 0 1 9-9Zm0 4a5 5 0 1 0 5 5a5 5 0 0 0-5-5Zm0 5h.1',
  plus: 'M5 12h14M12 5v14',
  play: 'M6 4l13 8-13 8z',
  right: 'M9 6l6 6-6 6',
  down: 'M6 9l6 6 6-6',
  reset: 'M20 11a8 8 0 1 0-2 6M20 4v7h-7',
  check: 'M4 12l5 5L20 6',
  x: 'M5 5l14 14M19 5 5 19',
  export: 'M12 3v12m-5-5 5 5 5-5M4 15v5h16v-5',
  external: 'M8 16 19 5M9 5h10v10',
  book: 'M3 4h6q3 0 3 2 0-2 3-2h6v15h-6q-3 0-3 2 0-2-3-2H3zM12 6v15',
  menu: 'M3 6h18M3 12h18M3 18h18',
  edit: 'm4 16 13-13 4 4-13 13H4zM14 6l4 4',
  info: 'M12 3a9 9 0 1 1 0 18 9 9 0 0 1 0-18ZM12 11v5m0-9v.1',
  box: 'M3 7l9-5 9 5v10l-9 5-9-5zM3 7l9 5 9-5m-9 5v10',
  lock: 'M5 10h14v11H5zM8 10V7a4 4 0 1 1 8 0v3m-4 5v2',
  align: 'M3 5h18M3 12h18M3 19h18M7 3v4m10 3v4m-8 3v4',
}
export const routes = {
  home: '评测概览',
  context: 'Context 选卷',
  studio: '场景工坊',
  time: '环境时间线',
  tasks: '动态命题',
  run: '评测控制台',
  lab: '实验室',
  quality: '基准质量',
  audit: '发布与审计',
}
export const strategies = {
  dynamic: '变化驱动',
  reserved: '保留固定时点＋动态',
  responsive: '即时检查＋撤权预留',
  fixed: '固定时点',
  static: '静态',
  coverage: '覆盖引导',
}
const labels = {
  ...strategies,
  fixed_at_detection: '同刻已有固定检查',
  missed_window: '变化在计划检查前已被覆盖',
  scheduled_overlap: '与固定检查时间重叠',
  quota: '题数已达上限',
  reserved_for_revocation: '为撤权检查保留额度',
  revocation_quota: '撤权检查额度不足',
  superseded_same_tick: '同一时刻已被后续变化替代',
  coalesced_same_tick: '同一时刻合并检查',
  new: '新事实',
  update: '事实更新',
  retract: '撤回',
  revoked: '权限撤销',
  restored: '恢复',
  conflict: '冲突',
  resolved: '冲突消解',
  expired: '过期',
  future_effective: '未来生效',
  evidence: '证据变化',
  pending: '待确认',
  preference: '偏好',
  requirements: '要求变化',
  reliability: '可靠性变化',
  irrelevant: '无关信息',
  duplicate: '重复投递',
  stale: '迟到旧版',
  suggestion: '提议',
  unrecognized: '未识别',
  negative: '负对照',
  counterfactual: '反事实',
  metamorphic: '变形测试',
  triggered: '变化触发',
  known: '已知',
  unknown: '未知',
  withheld: '拒绝披露',
  clarify: '需澄清',
  completed: '已完成',
  queued: '排队中',
  running: '运行中',
  failed: '失败',
  cancelled: '已取消',
  dead: '死信',
  active: '生效中',
  withdrawn: '已撤回',
  superseded: '已替代',
  PUBLISHED: '已发布',
  VALIDATED: '已验证',
  REJECTED: '已拒绝',
  PENDING_REVIEW: '待复核',
  INVALIDATED: '已失效',
}
const sutNames = {
  rule: '状态规则',
  keyword: '关键词检索',
  latest: '最后到达',
  miss_partial: '忽略局部更正',
  http: 'HTTP 服务',
  subprocess: '独立子进程',
}
export const $ = (id) => document.getElementById(id)
export const esc = (v) =>
  String(v ?? '—').replace(
    /[&<>"']/g,
    (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' })[c],
  )
export const icon = (id, size = 18) =>
  `<svg class="icon" aria-hidden="true" width="${size}" height="${size}" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="${paths[id] || ''}"/></svg>`
export const name = (k) => esc(Object.hasOwn(labels, k) ? labels[k] : k)
export const sut = (k) => esc(Object.hasOwn(sutNames, k) ? sutNames[k] : k)
export const short = (v) => esc(String(v ?? '—').slice(0, 10))
export const showTime = (t) => esc(t?.slice(11, 16))
export const stamp = (t) =>
  t
    ? esc(
        new Date(t).toLocaleString('zh-CN', {
          hour12: false,
          month: '2-digit',
          day: '2-digit',
          hour: '2-digit',
          minute: '2-digit',
          second: '2-digit',
        }),
      )
    : '—'
export const human = (n) =>
  n == null ? '—' : Number(n).toLocaleString('en-US', { maximumFractionDigits: 3 })
export const pct = (n) => (n == null ? '—' : human(Math.round(1000 * n) / 10) + '%')
export const dollars = (n) => (n == null ? '—' : '$' + Number(n).toFixed(4))
export const btn = (act, text, i = '', cls = 'btn', id = '') =>
  `<button type="button" class="${cls}" data-act="${act}" data-id="${esc(id)}">${i ? icon(i, 16) : ''}${esc(text)}</button>`
export const link = (act, text, id = '') =>
  `<button type="button" class="link" data-act="${act}" data-id="${esc(id)}">${esc(text)} ${icon('right', 14)}</button>`
export const badge = (text, c = 'gray', i = '') =>
  `<span class="badge ${c}">${i ? icon(i, 13) : ''}${text}</span>`
export const status = (s) =>
  badge(
    name(s),
    ['completed', 'active', 'PUBLISHED', 'VALIDATED'].includes(s)
      ? 'green'
      : ['failed', 'dead', 'REJECTED', 'INVALIDATED'].includes(s)
        ? 'red'
        : ['running', 'queued'].includes(s)
          ? 'blue'
          : 'gray',
  )
export const pass = (b) =>
  b == null ? '—' : b ? badge('通过', 'green', 'check') : badge('失败', 'red', 'x')
export const metric = (label, n, note, i, color = 'blue') =>
  `<article class="metric"><div class="row">${label}<span class="tile ${color}">${icon(i, 18)}</span></div><strong>${n}</strong><small>${note}</small></article>`
export const head = (title, subtitle = '', actions = '') =>
  `<div class="row heading"><div><h1>${title}</h1><div class="subtitle">${subtitle}</div></div><div class="actions">${actions}</div></div>`
export const panel = (title, body = '', actions = '', subtitle = '') =>
  `<section class="panel"><div class="panel-head"><div><h2>${title}</h2>${subtitle ? `<div class="subtitle">${subtitle}</div>` : ''}</div><div class="actions">${actions}</div></div>${body}</section>`
export const empty = (text) => `<div class="empty">${esc(text)}</div>`
export const banner = (text, c = 'blue') =>
  `<div class="banner ${c}">${icon('info', 17)}<span>${text}</span></div>`
export const code = (v) => `<pre>${esc(JSON.stringify(v, null, 2))}</pre>`
export const detail = (summary, v) => `<details><summary>${summary}</summary>${code(v)}</details>`
export const meta = (pairs) =>
  `<dl class="meta">${pairs.map(([k, v]) => `<dt>${k}</dt><dd>${v}</dd>`).join('')}</dl>`
export const table = (cols, rows) =>
  `<div class="scroll"><table><thead><tr>${cols.map((c) => `<th>${c}</th>`).join('')}</tr></thead><tbody>${rows.join('')}</tbody></table></div>`
export const tr = (cells, act = '', id = '', selected = false) =>
  `<tr ${act ? `data-act="${act}" data-id="${esc(id)}"` : ''} class="${selected ? 'selected' : ''}">${cells.map((c) => `<td>${c ?? '—'}</td>`).join('')}</tr>`
export const opts = (pairs, sel) =>
  pairs
    .map(
      ([k, l]) =>
        `<option value="${esc(k)}" ${String(k) === String(sel) ? 'selected' : ''}>${esc(l)}</option>`,
    )
    .join('')
export const field = (label, id, value, type = 'text', attr = '') =>
  `<label class="field">${label}<input type="${type}" id="${id}" value="${esc(value ?? '')}" ${attr}></label>`
export const select = (label, id, entries, sel) =>
  `<label class="field">${label}<select id="${id}">${opts(entries, sel)}</select></label>`
export const area = (label, id, text, rows = 3) =>
  `<label class="field">${label}<textarea id="${id}" rows="${rows}" spellcheck="false">${esc(text)}</textarea></label>`
export const check = (label, id, value = false) =>
  `<label class="switch"><input id="${id}" type="checkbox" ${value ? 'checked' : ''}><span>${label}</span></label>`
export const reference = (ref) =>
  table(
    ['字段', '状态', '值', '有效证据路径'],
    Object.entries(ref?.fields || {}).map(([k, f]) =>
      tr([
        esc(k),
        name(f.status),
        esc(f.value),
        f.proofs?.map((p) => p.map(esc).join(' + ')).join(' 或 ') || '—',
      ]),
    ),
  )
export const channel = (c) => badge(name(c), c === 'fixed' ? 'gray' : 'blue')
export function chrome(state) {
  const { data, screen, scenario } = state
  const items = Object.keys(routes)
    .filter((r) => r !== 'context' || data.role !== 'viewer')
    .map(
      (r, i) =>
        `${i === 0 ? '<label>工作空间</label>' : r === 'run' ? '<label>评测与治理</label>' : ''}<a href="#${r}" ${screen === r ? 'class="active" aria-current="page"' : ''}>${icon(r)}${routes[r]}</a>`,
    )
    .join('')
  $('side').innerHTML =
    `<a href="#home" class="brand"><img src="/mark.svg" alt=""><div><strong>Dynamic</strong><small>Benchmark Engine</small></div></a><nav>${items}</nav>
    <div class="foot"><a href="/docs" target="_blank" rel="noopener">${icon('book', 17)}API 文档 ${icon('external', 15)}</a>
    <button data-act="auth"><span class="avatar">${icon('lock', 16)}</span><span class="wrap"><b>${esc(data.tenant)}</b><small>${esc(data.role)}</small></span></button></div>`
  $('top').innerHTML =
    `<div class="crumbs"><button class="mobile icon-btn" data-act="menu" aria-label="导航">${icon('menu')}</button><span class="desktop">Data &amp; Context</span><span class="desktop">${icon('right', 13)}</span><b>${routes[screen]}</b></div>
    <div class="topright"><span class="dot-label desktop"><i class="dot"></i>合成数据</span><div class="line desktop"></div>
    ${
      scenario && screen !== 'context'
        ? `<label class="picker">${icon('box', 16)}<select aria-label="切换场景" id="scene">${opts(
            [...data.scenarios.filter((s) => s.id !== scenario.id), scenario].map((s) => [
              s.id,
              s.title,
            ]),
            scenario.id,
          )}</select>${icon('down', 14)}</label>`
        : ''
    }
    <button type="button" class="icon-btn" data-act="refresh" aria-label="刷新数据" title="刷新数据">${icon('reset', 17)}</button></div>`
  document.title = routes[screen] + ' · Dynamic Benchmark Engine'
}

let timer
export function toast(message, error = false) {
  clearTimeout(timer)
  const el = $('message')
  el.className = error ? 'show error' : 'show'
  el.textContent = message
  timer = setTimeout(() => (el.className = ''), error ? 7000 : 3200)
}
export function modal(title, body, action, text = '保存') {
  $('popup').innerHTML =
    `<div class="row"><h2 id="dialog-title">${esc(title)}</h2><button aria-label="关闭" class="icon-btn" data-act="close">${icon('x')}</button></div>
    <form id="modal-form">${body}${action ? `<div class="actions">${btn('close', '取消')}<button type="submit" class="btn primary">${esc(text)}</button></div>` : ''}<span id="modal-error" class="danger wrap" role="alert"></span></form>`
  $('modal-form').dataset.submit = action || 'close'
  $('popup').showModal()
}
