import {
  $,
  esc,
  short,
  showTime,
  stamp,
  name,
  sut,
  human,
  pct,
  dollars,
  btn,
  link,
  badge,
  status,
  metric,
  head,
  panel,
  empty,
  banner,
  detail,
  meta,
  table,
  tr,
} from './ui.js'

export function runList(runs, title = '最近评测', actions = '') {
  const statuses = (rows) =>
    `<div class="track">${rows
      .slice(0, 18)
      .map(
        (r) =>
          `<i class="${r.verdict.passed ? '' : 'fail'}" title="${showTime(r.at)} · ${name(r.channel)} · ${r.verdict.passed ? '通过' : '失败'}"></i>`,
      )
      .join('')}${rows.length > 18 ? '…' : ''}</div>`
  const map = {
    rule: ['R', 'blue'],
    keyword: ['K', 'purple'],
    latest: ['L', 'green'],
    miss_partial: ['M', 'orange'],
  }
  const content = runs.length
    ? table(
        ['被测系统', '运行状态', '严格通过率', '检查点结果', 'Token 估算', '耗时', '启动时间', ''],
        runs.map((r) => {
          const m = r.report?.metrics
          const [letter, c] = Object.hasOwn(map, r.candidate)
            ? map[r.candidate]
            : [esc(r.candidate[0].toUpperCase()), 'gray']
          return tr(
            [
              `<div class="group"><span class="tile ${c}">${letter}</span><span>${sut(r.candidate)}</span></div>`,
              status(r.status),
              m
                ? `<b>${pct(m.strict)}</b> <small>${human(m.passed)}/${human(m.total)}</small>`
                : '—',
              r.report ? statuses(r.report.rows) : '—',
              human(m?.tokens),
              m ? human(m.elapsed_ms) + ' ms' : '—',
              stamp(r.created_at),
              link('open-run', '详情', r.id),
            ],
            'open-run',
            r.id,
          )
        }),
      )
    : empty('本版本还没有评测记录')
  return panel(title, '<div class="runs-table">' + content + '</div>', actions)
}
function plotData(bundle) {
  const ticks = [...new Set([...bundle.changes, ...bundle.tasks].map((t) => t.at))].sort()
  return ticks.map((t) => ({
    at: t,
    generated: bundle.tasks.filter((x) => x.at <= t).length,
    positive: bundle.changes.filter((x) => x.positive && x.at <= t).length,
    dynamic: bundle.tasks.filter((x) => x.at === t && ['dynamic', 'coverage'].includes(x.channel))
      .length,
  }))
}
export function drawChart(bundle) {
  const container = $('chart')
  if (!container || !bundle) return
  const dat = plotData(bundle)
  if (!dat.length) return
  const w = Math.max(260, container.clientWidth - 24),
    h = container.querySelector('svg').clientHeight
  const top = 25,
    base = h - 30,
    left = 28,
    right = w - 24
  const step = Math.max(
    1,
    Math.ceil(Math.max(...dat.map((p) => Math.max(p.generated, p.positive))) / 4),
  )
  const x = (i) => left + ((right - left) * i) / Math.max(1, dat.length - 1)
  const y = (k) => base - (k / (step * 4)) * (base - top)
  const path = (k) => dat.map((p, i) => `${i ? 'L' : 'M'}${x(i)},${y(p[k])}`).join(' ')
  const lines = Array.from(
    { length: 5 },
    (_, i) =>
      `<path d="M${left} ${y(i * step)} H${right}" stroke="#e3e9f3" stroke-dasharray="${i ? '4 4' : 'none'}"/><text x="${left - 11}" y="${y(i * step) + 4}" text-anchor="end">${i * step}</text>`,
  ).join('')
  const stride = Math.ceil(dat.length / Math.max(2, Math.floor(w / 62)))
  const xlabels = dat
    .map((p, i) =>
      i % stride
        ? ''
        : `<text x="${x(i)}" y="${base + 22}" text-anchor="middle">${showTime(p.at)}</text>`,
    )
    .join('')
  const curves = [
    ['generated', '#4465ef'],
    ['positive', '#11a68e'],
  ]
    .map(
      ([k, c]) => `
    <path d="${path(k)} L${x(dat.length - 1)} ${base} H${left} Z" fill="url(#${k})"/>
    <path d="${path(k)}" fill="none" stroke="${c}" stroke-width="2.5" stroke-linejoin="round"/>
    ${dat.length < 35 ? dat.map((p, i) => `<circle cx="${x(i)}" cy="${y(p[k])}" r="3.6" fill="white" stroke="${c}" stroke-width="2"/>`).join('') : ''}`,
    )
    .join('')
  const tag = dat.findIndex((p) => p.dynamic)
  const tx = tag >= 0 ? Math.max(51, Math.min(x(tag), w - 48)) : 0
  const annotation =
    tag < 0
      ? ''
      : `<path d="M${x(tag)} 31V${base}" stroke="#9faffe" stroke-dasharray="4 4"/><rect x="${tx - 39}" y="7" width="78" height="23" rx="5" fill="#edf1ff"/><text x="${tx}" y="23" fill="#385adc" font-size="11" text-anchor="middle">动态命题 +${dat[tag].dynamic}</text>`
  const dx = (right - left) / Math.max(1, dat.length - 1)
  const hover = dat
    .map(
      (p, i) =>
        `<g class="hover" data-point="${i}"><path d="M${x(i)} ${top}V${base}" stroke="#b4bfd5"/><rect x="${x(i) - dx / 2}" y="0" width="${dx}" height="${base}" fill="transparent"/></g>`,
    )
    .join('')
  container.querySelector('svg').innerHTML = `<defs>
    <linearGradient id="generated" x2="0" y2="1"><stop stop-color="#4465ef" stop-opacity=".19"/><stop offset="1" stop-color="#4465ef" stop-opacity=".02"/></linearGradient>
    <linearGradient id="positive" x2="0" y2="1"><stop stop-color="#11a68e" stop-opacity=".11"/><stop offset="1" stop-color="#11a68e" stop-opacity=".01"/></linearGradient>
    </defs><g fill="#73829b" font-size="11.5" font-family="Arial, sans-serif">${lines}${xlabels}${annotation}${curves}${hover}</g>`
  const tip = $('chart-tip')
  container.onpointermove = (e) => {
    const index = e.target.closest('[data-point]')?.dataset.point
    const p = dat[index]
    tip.hidden = !p
    if (!p) return
    tip.style.left = `${x(index) + (x(index) > w / 2 ? -110 : 22)}px`
    tip.innerHTML = `<strong>${showTime(p.at)}</strong><br>已生成试题　${p.generated}<br>有效变化　${p.positive}`
  }
  container.onpointerleave = () => (tip.hidden = true)
}
function qualityCard(q) {
  const current = q.stages?.[q.coverage_basis]
  const ring = `<div class="ring"><svg viewBox="0 0 100 100" role="img" aria-label="动态覆盖率 ${pct(q.coverage)}">
  <circle cx="50" cy="50" r="42" fill="none" stroke="#edf1f8" stroke-width="9"/>
  <circle cx="50" cy="50" r="42" fill="none" stroke="#4262e9" stroke-width="9" pathLength="100" stroke-dasharray="${Number(q.coverage || 0) * 100} 100"/></svg>
  <div class="center"><b>${pct(q.coverage)}</b><small>动态覆盖率</small></div></div>`
  const rows = [
    ['动态目标', q.targets, '#a4b1cc'],
    [q.coverage_basis === 'published' ? '已发布覆盖' : '已验证覆盖', current, '#4262e9'],
    ['覆盖缺口', q.gaps.length, '#e99a45'],
  ]
  return panel(
    '基准质量',
    `<div class="ring-row">${ring}<div class="stack">${rows.map(([k, v, c]) => `<div class="row"><span class="dot-label"><i class="dot" style="background:${c}"></i>${k}</span><strong>${human(v)}</strong></div>`).join('')}</div></div>
  <div class="quality-rows"><div class="qualityline"><span>变化检测精确率</span><strong>${pct(q.precision)}</strong></div><div class="qualityline"><span>变化检测召回率</span><strong>${pct(q.recall)}</strong></div></div>`,
    link('quality', '查看详情'),
  )
}
export function overview(state) {
  const { data, bundle: b, release: r, scenario: s } = state
  const o = data.overview
  if (!b)
    return (
      head('评测概览', '工作区汇总 · 只读权限') +
      `<div class="kpis">${metric('环境数', human(o.environments), '工作区', 'box') + metric('观测记录', human(o.observations), '已保存', 'db', 'green') + metric('发布版本', human(o.releases), '累计', 'audit', 'purple') + metric('评测运行', human(o.runs), '累计', 'signal', 'orange')}</div>` +
      banner('查看原始观测、参考和评测明细需要评审权限。')
    )
  const q = b.quality
  const runs = data.runs.filter((x) => x.release_id === r?.id)
  const validChanges = b.changes.filter((c) => c.positive).length
  const dynamic = b.tasks.filter((t) => ['dynamic', 'coverage'].includes(t.channel)).length
  const versions = data.releases.filter((x) => x.scenario_id === s.id).length
  return (
    head(
      '评测概览',
      `${esc(s.title)}　/　${r ? name(r.strategy) + ' · ' + short(r.digest) : '未发布预览'}　/　合成数据`,
      btn('studio', '编辑场景', 'edit') + btn('launch', '启动评测', 'play', 'btn primary'),
    ) +
    `<div class="kpis">
    ${metric('观测记录', human(s.observations.length), `来自 ${new Set(s.observations.map((x) => x.source)).size} 个数据源`, 'db')}
    ${metric('有效变化', human(validChanges), `另有 ${b.changes.length - validChanges} 条非变化记录`, 'signal', 'green')}
    ${metric('已生成试题', human(q.generated), `动态新增 ${dynamic} 题 · 已验证 ${human(q.validated)} 题`, 'tasks', 'purple')}
    ${metric('评测运行', human(o.runs), `工作区总成本 ${dollars(o.cost)}`, 'run', 'orange')}
  </div><div class="chart-row">
    ${panel(
      '命题轨迹',
      `<div class="legend"><span><i style="background:#4465ef"></i>已生成试题</span><span><i style="background:#11a68e"></i>有效变化</span><span class="muted">按时点累计</span></div>
      <div class="chart" id="chart"><svg role="img" aria-label="按事件时点累计的已生成题数和已检出变化量"></svg><div id="chart-tip" hidden class="graph-tip"></div></div>`,
      link('time', '查看时间线'),
    )}
    ${qualityCard(q)}
  </div>
  ${runList(runs, '本版本评测', link('run', '评测控制台'))}
  <div class="muted group"><small>工作区汇总</small><small>${human(o.environments)} 个环境 · ${human(o.observations)} 条观测 · ${human(o.changes)} 次变化 · ${human(o.generated)} 题 · ${human(o.validated)} 题已验证 · ${human(o.releases)} 个发布版本（当前场景 ${versions} 个） · ${human(o.gaps)} 个覆盖缺口</small></div>`
  )
}

export function quality({ bundle: b, release: r, data }) {
  const run = data.runs.find((x) => x.release_id === r?.id && x.report?.quality)
  const q = run?.report?.quality || b.quality
  const rows = [
    ['检测精确率', q.precision],
    ['检测召回率', q.recall],
    ['负对照误报率', q.negative_false_positive_rate],
    ['动态覆盖率', q.coverage],
    ['验证通过率', q.validation_yield],
    ['错误接受率', q.false_acceptance],
    ['错误拒绝率', q.false_rejection],
    ['反事实一致性', q.counterfactual],
    ['人工参考核验', q.reference_quality],
  ]
  const stages = [
    ['原始目标', 'targets'],
    ['检出', 'detected'],
    ['生成', 'generated'],
    ['验证', 'validated'],
    ['发布', 'published'],
    ['执行', 'executed'],
    ['评分', 'scored'],
  ]
  const flow = table(
    [
      '原始目标',
      '投递',
      '时刻',
      '计入动态分母',
      '检出',
      '生成',
      '验证',
      '发布',
      '执行',
      '评分',
      '未完成原因',
    ],
    (q.flow || []).map((f) =>
      tr([
        short(f.id),
        esc(f.delivery),
        showTime(f.at),
        f.eligible ? '是' : '否',
        f.detected ? '是' : '否',
        ...stages.slice(2).map(([, k]) => f[k]?.length),
        esc(f.reason),
      ]),
    ),
  )
  return (
    head(
      '基准质量',
      `${run ? '运行 ' + short(run.id) : '制卷阶段'} · 仅衡量试卷与考官`,
      btn('lab', '缺陷对照实验', 'lab'),
    ) +
    `<div class="kpis">${metric('正向事件', human(q.positive), `检出并匹配 ${human(q.true_positive)} 个`, 'signal') + metric('负对照事件', human(q.negative), `误报 ${human(q.negative_fp)} 个`, 'goal', 'orange') + metric('独立考点', human(q.unique_units), `候选题 ${human(q.generated)} 个`, 'tasks', 'purple') + metric('覆盖缺口', human(q.gaps.length), `动态分母 ${human(q.targets)} 个`, 'quality', 'green')}</div>
    <div class="pair">${panel(
      '动态目标转化',
      `<div class="block stack">${stages
        .map(([text, k]) => {
          const n = k === 'targets' ? q.targets : q.stages?.[k]
          return `<div><div class="row"><span>${text}</span><b>${human(n)} / ${human(q.targets)}</b></div><div class="progress"><div style="width:${q.targets ? (100 * n) / q.targets : 0}%"></div></div></div>`
        })
        .join('')}</div>`,
    )}${panel('检测与评分器探针', `<div class="quality-rows">${rows.map(([l, n]) => `<div class="qualityline"><span>${l}</span><strong>${pct(n)}</strong></div>`).join('')}</div>`)}</div>
    ${panel('目标追踪', flow, '', '固定时点已覆盖的事件保留在表中，单独列出动态分母。')}
    ${banner('单场景的连续检查点存在相关性，不据此推断总体置信区间。错误接受与拒绝率使用合成验证探针，横线表示没有可用分母或独立核验。', 'gray')}
    ${developmentAudit(data)}
    ${panel('覆盖缺口与原始数据', `<div class="block stack">${q.gaps.length ? q.gaps.map((g) => banner(showTime(g.at) + ' · ' + esc(g.reason), 'orange')).join('') : '未发现覆盖缺口'}${detail('查看质量报告 JSON', q)}</div>`)}`
  )
}

function developmentAudit(data) {
  const { study, calibration } = data
  if (!study?.strategies || !calibration?.counts) return ''
  const counts = calibration.counts
  const rows = Object.entries(study.strategies).map(([strategy, v]) => {
    const ci = v.hit_rate
    return tr([
      name(strategy),
      human(v.tasks),
      human(v.detected) + ' / ' + human(v.unique_mutants),
      human(v.family_mutant_hits) + ' / ' + human(v.family_mutant_total),
      pct(ci.estimate),
      pct(ci.lower) + ' – ' + pct(ci.upper),
      human(v.calls),
      human(v.tokens),
    ])
  })
  const result = table(
    [
      '策略',
      '题数',
      '检出缺陷种类',
      '场景族 × 缺陷',
      '检出率',
      '95% 置信区间',
      '调用',
      'Token 估算',
    ],
    rows,
  )
  const points = (v) => human(Math.round(v * 1000) / 10) + ' pp'
  const paired = table(
    ['能力差异', '净增检出率', '95% 配对区间', '仅前者检出', '仅后者检出'],
    (study.comparisons || []).map((p) =>
      tr([
        name(p.right) + ' − ' + name(p.left),
        points(p.marginal.estimate),
        points(p.marginal.lower) + ' 至 ' + points(p.marginal.upper),
        human(p.only_right.length),
        human(p.only_left.length),
      ]),
    ),
  )
  const audit = meta([
    ['参考答案核验', human(counts.references_correct) + ' / ' + human(counts.ticks)],
    ['目标核验', human(counts.targets_correct) + ' / ' + human(counts.ticks)],
    ['正确对照', human(counts.accepted_controls) + ' 份 · 误拒 ' + human(counts.false_reject)],
    ['错误对照', human(counts.rejected_controls) + ' 份 · 误收 ' + human(counts.false_accept)],
  ])
  return panel(
    '合成开发集 · 缺陷检出对照',
    result +
      `<div class="block stack">
  <h3>配对差异（百分点）</h3>${paired}
  ${banner('此快照独立于当前场景。区间按场景族做 Bootstrap 重采样，反映合成族间差异。', 'gray')}
  <h3>独立测试向量核验</h3>${audit}${detail('公开开发集统计与预登记摘要', { study, calibration })}</div>`,
    badge('离线快照', 'purple'),
    `${human(study.families)} 个场景族 · ${human(study.streams)} 条事件流 · 无人工盲审`,
  )
}
