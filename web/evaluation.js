import {
  $,
  esc,
  icon,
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
  pass,
  metric,
  head,
  panel,
  empty,
  banner,
  detail,
  meta,
  table,
  tr,
  opts,
  select,
  field,
  check,
  channel,
  modal,
  strategies,
} from './ui.js'
import { runList } from './dashboard.js'

export function candidateOptions(data) {
  const descriptions = {
    rule: '状态规则',
    latest: '最后到达',
    keyword: '关键词检索',
    miss_partial: '忽略局部更正',
    http: '外部 HTTP',
    subprocess: '独立子进程',
  }
  return [...data.candidates]
    .sort((a, b) => Number(data.defects.includes(a)) - Number(data.defects.includes(b)))
    .map((n) => [
      n,
      (data.defects.includes(n) ? '缺陷 · ' : '') +
        (Object.hasOwn(descriptions, n) ? descriptions[n] + ' / ' : '') +
        n,
    ])
}

const budgetLabels = {
  timeout_ms: '超时（ms）',
  max_bytes: '输出上限（B）',
  max_tokens: 'Token 预算',
  max_calls: '调用预算',
  max_cost: '成本上限',
  retries: '重试次数',
  memory_mb: '内存（MB）',
  concurrency: '并发上限',
}
export function launch({ data, bundle: b, release: r, chosen }, only) {
  modal(
    only ? '重跑单个检查点' : '启动评测',
    banner(
      r
        ? `已签名试卷 ${short(r.digest)} · ${name(r.strategy)} · ${only ? '1 个检查点' : human(r.tasks) + ' 道题'}`
        : '当前是未发布的预览，启动时将先验证并发布本版试卷。',
    ) +
      select('被测系统 · SUT', 'candidate', candidateOptions(data), chosen || 'rule') +
      select(
        '观测交付方式',
        'mode',
        [
          ['snapshot', '快照回放'],
          ['push', '按序推送'],
          ['pull', '受控拉取'],
        ],
        'snapshot',
      ) +
      (only
        ? banner('将产生新的运行记录。若只想重算评分，请使用「重判原答卷」。', 'orange')
        : `<details><summary>调整执行预算</summary>
      <div class="pair">${Object.entries(budgetLabels)
        .map(([k, l]) =>
          field(l, 'b-' + k, b.spec.budget[k], 'number', 'step="any" min="0" required'),
        )
        .join(
          '',
        )}</div><p class="subtitle">修改预算会重新验证并发布新版本。资源限制能力取决于适配器。</p></details>`),
    'start',
    r ? '确认运行' : '发布并运行',
  )
}
export function readBudget(b) {
  const budget = { ...b.spec.budget }
  for (const key of Object.keys(budgetLabels))
    if ($('b-' + key)) budget[key] = Number($('b-' + key).value)
  return budget
}
function rowDetails(r, canRun) {
  const values = table(
    ['字段', '提交值 / 状态', '所引证据', '独立参考', '可接受证据路径', '判决'],
    [...new Set([...Object.keys(r.reference.fields), ...Object.keys(r.answer?.fields || {})])].map(
      (k) => {
        const f = r.answer?.fields?.[k],
          g = r.reference.fields[k]
        return tr([
          esc(k),
          f?.value != null ? esc(f.value) : name(f?.status),
          Array.isArray(f?.evidence) ? f.evidence.map(esc).join(', ') || '—' : '—',
          g?.value != null ? esc(g.value) : name(g?.status),
          g?.proofs?.map((p) => p.map(esc).join(' + ')).join(' 或 ') || '—',
          pass(r.verdict.fields[k]),
        ])
      },
    ),
  )
  return panel(
    '逐字段判决 · ' + showTime(r.at),
    values +
      `<div class="block stack">${r.verdict.reasons?.length ? banner(r.verdict.reasons.map(esc).join(' · '), 'red') : ''}
    ${meta([
      ['试题 ID', esc(r.item)],
      ['执行尝试', human(r.attempts.length)],
      ['请求摘要', `<span class="num">${esc(r.request_digest)}</span>`],
      ['答卷摘要', `<span class="num">${esc(r.submission_digest)}</span>`],
    ])}
    ${detail('尝试记录与资源消耗', { attempts: r.attempts, usage: r.usage }) + detail('候选答卷、独立参考和判决', r)}</div>`,
    pass(r.verdict.passed) +
      btn('row-origin', '命题证据', 'tasks', 'btn tiny', r.item) +
      (canRun ? btn('retry-row', '重跑此题', 'reset', 'btn tiny', r.item) : ''),
  )
}
export function consoleView({ data, release, run: r, rowId, regraded, partial }) {
  const title = head(
    '评测控制台',
    `${release ? '试卷 ' + short(release.digest) : '未发布预览'} · 答卷与参考按字段判分`,
    btn('register', '注册别名', 'plus') + btn('launch', '启动评测', 'play', 'btn primary'),
  )
  const runs = data.runs.filter((x) => x.release_id === release?.id)
  if (!r) return title + runList(runs, '本版本运行', btn('history', '全部运行', 'time', 'btn tiny'))
  const report = regraded || r.report
  const pending = ['queued', 'running'].includes(r.status)
  const rows = report?.rows || partial || []
  const sel = rows.find((x) => x.item === rowId) || rows.find((x) => !x.verdict.passed) || rows[0]
  const m = report?.metrics
  const pick = `<select id="pick-run" aria-label="选择运行记录" class="inline">${opts(
    [r, ...runs.filter((x) => x.id !== r.id)].map((x) => [
      x.id,
      x.candidate + ' · ' + x.id.slice(0, 11),
    ]),
    r.id,
  )}</select>`
  const tools =
    (pending ? btn('cancel', '取消运行', 'x', 'btn danger', r.id) : '') +
    (report
      ? btn('replay', '重判原答卷', 'reset', 'btn', r.id) +
        btn('export-run', '导出报告', 'export', 'btn', r.id)
      : '')
  const active = panel(
    `<span class="group">${sut(r.candidate)} ${status(r.status)} ${regraded ? badge('已重判', 'purple') : ''}</span>`,
    `<div class="block stack tight"><div class="row"><small class="wrap">${esc(r.id)} · ${esc(r.mode)}</small><b>${r.progress} / ${r.total}</b></div>
    <div class="progress"><div style="width:${r.total ? (r.progress * 100) / r.total : 0}%"></div></div>${r.error ? banner(esc(r.error), 'red') : ''}</div>`,
    pick + tools,
  )
  const scores = m
    ? `<div class="kpis">${metric('严格通过率', pct(m.strict), human(m.passed) + ' / ' + human(m.total) + ' 题', 'goal') + metric('字段正确率', pct(m.field_accuracy), '事实召回率 ' + pct(m.recall), 'quality', 'green') + metric('证据精确率', pct(m.evidence_precision), '证据召回率 ' + pct(m.evidence_recall), 'tasks', 'purple') + metric('Token 估算', human(m.tokens), dollars(m.cost) + ' · ' + human(m.calls) + ' 次调用', 'signal', 'orange')}</div>`
    : ''
  const checks = rows.length
    ? panel(
        '检查点结果',
        table(
          ['查询时刻', '通道', '检查点', '尝试次数', 'Token 估算', '耗时', '判决', ''],
          rows.map((row) =>
            tr(
              [
                showTime(row.at),
                channel(row.channel),
                short(row.item),
                row.attempts.length,
                human(row.usage.tokens),
                human(row.usage.elapsed_ms) + ' ms',
                pass(row.verdict.passed),
                link('row', '检查答卷', row.item),
              ],
              'row',
              row.item,
              sel === row,
            ),
          ),
        ),
        m ? btn('all-metrics', '全部指标', 'signal', 'btn tiny') : '',
      )
    : ''
  return (
    title +
    active +
    scores +
    checks +
    (sel
      ? `<div id="judgment">${rowDetails(sel, release?.status === 'active' && !pending)}</div>`
      : '') +
    runList(runs, '本版本运行', btn('history', '全部运行', 'time', 'btn tiny'))
  )
}
function four(result) {
  if (!result) return empty('点击「运行四臂实验」执行标准聚餐回归和短暂变化实验')
  const t = result.transient
  const interventions = { A: '插入更正', B: '移除更正', C: '替换为重复消息', D: '切断变化输出' }
  return (
    table(
      [
        '组别',
        '干预',
        '目标',
        '生成',
        '验证',
        '发布',
        '执行',
        '评分',
        '覆盖率',
        '后三题地点',
        '结论',
      ],
      result.arms.map((a) =>
        tr([
          badge(esc(a.arm), 'blue'),
          esc(interventions[a.arm]),
          a.targets,
          a.generated,
          a.validated,
          a.published,
          a.executed,
          a.scored,
          a.targets ? human(a.published) + ' / ' + human(a.targets) + ' · ' + pct(a.coverage) : '—',
          a.later.map(esc).join(' · '),
          pass(a.passed),
        ]),
      ),
    ) +
    `<div class="block stack"><div class="row"><h3>短暂变化实验</h3>${pass(t.passed)}</div>
    ${meta([
      ['故障系统', sut('miss_partial')],
      ['固定检查点', t.fixed_passed + ' / ' + t.fixed_total + ' 通过'],
      ['动态试卷', t.dynamic_passed + ' / ' + t.dynamic_total + ' 通过'],
      [
        '中间时点',
        showTime(t.at) +
          ' · 参考 ' +
          esc(t.expected) +
          ' (' +
          esc(t.expected_proof) +
          ') · 提交 ' +
          esc(t.actual) +
          ' (' +
          esc(t.actual_proof) +
          ')',
      ],
      ['前缀保持一致', pass(t.prefix_equal)],
      ['延迟导致错过窗口', pass(t.late_dispatch_missed)],
    ])}
    ${banner('覆盖率仅针对干预目标，零分母显示为横线。短暂变化回归使用了额外检查点，请另行比较等预算实验。', 'gray') + detail('完整验收结果', result)}</div>`
  )
}
function compare(result) {
  if (!result) return empty('针对当前场景执行四种策略下的缺陷注入与配对核验')
  return (
    table(
      [
        '策略',
        '题数 / 上限',
        '发现缺陷',
        '遗漏',
        '对照失败',
        '误拒探针',
        '调用',
        'Token 估算',
        '成本',
      ],
      result.strategies.map((a) =>
        tr([
          name(a.strategy),
          a.tasks + ' / ' + a.quota,
          a.defects.length,
          a.missed.length,
          a.control_failures,
          a.false_rejections,
          human(a.calls),
          human(a.tokens),
          dollars(a.cost),
        ]),
      ),
    ) +
    `<div class="block stack">${meta(
      [
        ['静态与动态均发现', result.both],
        ['仅动态发现', result.dynamic_only],
        ['仅静态发现', result.static_only],
        ['双方均未发现', result.neither],
        ['动态相对固定新增', result.dynamic_over_fixed],
        ['固定相对动态新增', result.fixed_over_dynamic],
      ].map(([k, v]) => [k, v.map(esc).join('、') || '无']),
    )}
    ${detail('全部缺陷证据与成本', result)}</div>`
  )
}
export function lab({ bundle: b, scenario: s, data, acceptance, comparison, chosen }) {
  const spec = b.spec
  const controls = `<div class="block stack"><div class="pair">${select('出题策略', 'strategy', Object.entries(strategies), spec.strategy)}
    ${select(
      '检测方式',
      'detection',
      [
        ['hybrid', '混合'],
        ['raw', '原文'],
        ['structured', '结构化'],
      ],
      spec.detection,
    )}
    ${field('调度延迟（秒）', 'delay', spec.delay, 'number', 'min="0"') + field('题数上限', 'quota', spec.quota, 'number', 'min="1" max="256"')}
    </div>
    <p class="subtitle">「保留固定时点＋动态」先保留全部 ${s.fixed.length} 个固定检查点，再按时序用剩余额度增补变化题及所选诊断题。「即时检查＋撤权预留」从剩余额度中为首次撤权预留 1 题，正变化立即检查，延迟只用于负对照。动态覆盖率只计直接触发的目标。</p>
    ${check('启用变化检测', 'detector', spec.detector)}
    <div class="group">${['negative', 'counterfactual', 'metamorphic'].map((k) => check(name(k), k, spec.channels.includes(k))).join('')}</div>
    ${select('被测系统与故障注入', 'inject', candidateOptions(data), chosen || 'rule')}
    <div class="actions">${btn('apply-lab', '验证试卷', 'check') + btn('lab-run', '开始评测', 'play', 'btn primary')}</div></div>`
  const events = `<div class="block stack">${s.observations.map((o, i) => `<div class="row"><span class="wrap"><small class="num">${showTime(o.available_at)}　</small>${esc(o.text)}</span>${btn('remove-event', '移除', '', 'link danger', i)}</div>`).join('')}
    <div class="actions">${btn('new-event', '插入观测', 'plus') + btn('reset-recipe', '恢复原配方', 'reset')}</div></div>`
  return (
    head(
      '实验室',
      '选择场景和策略即可重编试卷。标准回归单独运行，使用冻结的聚餐场景。',
      link('tasks', '查看当前试卷'),
    ) +
    `<div class="pair">${panel('实验配置', controls, badge(b.quality.validated + ' / ' + b.tasks.length + ' 题已验证', 'blue')) + panel('观测干预', events, badge(esc(s.title)))}</div>` +
    panel(
      '四臂对照与短暂变化',
      four(acceptance),
      (acceptance ? pass(acceptance.passed) : '') +
        btn('acceptance', '运行四臂实验', 'lab', 'btn primary'),
      'E01 + E02 · 本地规则系统 · 合成数据',
    ) +
    panel(
      '策略与缺陷检出',
      compare(comparison),
      btn('compare', '比较四种策略', 'signal', 'btn'),
      esc(s.title) + ' · 原四种策略各限六题，独立于上方实验配置，按实际调用统计',
    )
  )
}
export function labSpec(b) {
  if (
    ['reserved', 'responsive'].includes($('strategy').value) &&
    Number($('quota').value) < b.scenario.fixed.length
  )
    throw new Error('保留全部固定时点至少需要 ' + b.scenario.fixed.length + ' 道题，请提高题数上限。')
  return {
    ...b.spec,
    strategy: $('strategy').value,
    detection: $('detection').value,
    detector: $('detector').checked,
    delay: Number($('delay').value),
    quota: Number($('quota').value),
    channels: ['negative', 'counterfactual', 'metamorphic'].filter((k) => $(k).checked),
  }
}

export function audit({ data, release: r }) {
  const versions = data.releases.map((x) => [x.id, x.title + ' · ' + x.digest.slice(0, 9)])
  const rows = table(
    ['场景 / 版本', '版本摘要', '生成策略', '题数', '状态', '发布时间', ''],
    data.releases.map((v) =>
      tr(
        [
          esc(v.title) + ' · v' + esc(v.revision),
          `<span class="num">${short(v.digest)}</span>`,
          name(v.strategy),
          v.tasks,
          status(v.status),
          stamp(v.created_at),
          `<div class="group">${btn('manifest', '清单', '', 'link', v.id) + btn('export-release', '导出', '', 'link', v.id) + (v.status === 'withdrawn' ? '' : v.status === 'active' ? btn('withdraw', '撤回', '', 'link danger', v.id) : btn('rollback', '回滚至此', '', 'link', v.id))}</div>`,
        ],
        '',
        null,
        v.id === r?.id,
      ),
    ),
  )
  const picker =
    versions.length > 1
      ? `<div class="block group">
  <select class="inline" aria-label="旧版本" id="old">${opts(versions, versions[1][0])}</select>${icon('right', 15)}<select class="inline" aria-label="新版本" id="new">${opts(versions, versions[0][0])}</select>${btn('diff', '比较版本', 'align')}</div>`
      : ''
  const events = table(
    ['序号', '时间', '操作', '对象', '原因 / 摘要', '记录哈希'],
    data.audit.map((a, i) =>
      tr([
        a.seq,
        stamp(a.at),
        esc(a.action),
        short(a.object_id),
        `<div class="wrap" style="max-width:320px">${esc(a.reason)}</div>`,
        link('audit-detail', a.hash.slice(0, 12), i),
      ]),
    ),
  )
  return (
    head(
      '发布与审计',
      '签名版本、验证证据与操作记录 · 导出的试卷含私有参考',
      btn('history', '历史评测', 'time') +
        btn('verify-chain', '校验审计链', 'quality', 'btn primary'),
    ) +
    panel('版本历史', rows + picker, btn('publish', '发布当前试卷', 'plus', 'btn tiny')) +
    panel('审计记录', events, badge('最近 ' + data.audit.length + ' 条'))
  )
}
