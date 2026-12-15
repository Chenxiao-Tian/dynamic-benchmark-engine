// Local examiner console. Credentials are held in memory only.
import {
  $,
  routes,
  esc,
  btn,
  status,
  banner,
  empty,
  meta,
  code,
  detail,
  select,
  area,
  field,
  modal,
  chrome,
  toast,
} from './ui.js'
import { context, loadContext, changeContext, markDraft } from './context.js'
import { overview, quality, drawChart, runList } from './dashboard.js'
import {
  studio,
  timeline,
  tasks,
  editScene,
  readScene,
  editEvent,
  readEvent,
  fromDate,
} from './scenario.js'
import {
  audit,
  lab,
  consoleView,
  launch,
  readBudget,
  labSpec,
  candidateOptions,
} from './evaluation.js'

const views = {
  home: overview,
  context,
  quality,
  studio,
  time: timeline,
  tasks,
  run: consoleView,
  lab,
  audit,
}
const state = { screen: 'home', chosen: 'rule' }
let token = '',
  pollTimer,
  busy = false,
  selectedIndex,
  selectedItem,
  single,
  transition
const escPath = encodeURIComponent
const getScreen = () =>
  Object.hasOwn(routes, location.hash.slice(1)) ? location.hash.slice(1) : 'home'
const close = () => $('popup').close()
$('popup').addEventListener('close', () => {
  if (!$('popup').open) $('popup').replaceChildren()
})
const val = (id) => $(id).value.trim()
async function api(path, body, download) {
  const headers = {}
  if (token) headers.Authorization = 'Bearer ' + token
  const options = { headers, cache: 'no-store', redirect: 'error' }
  if (body !== undefined) {
    headers['Content-Type'] = 'application/json'
    headers['Idempotency-Key'] = crypto.randomUUID()
    options.method = 'POST'
    options.body = JSON.stringify(body)
  }
  const response = await fetch('/api/v1' + path, options)
  if (!response.ok) {
    const error = await response.json().catch(() => ({}))
    if (response.status === 401 && !$('popup').open) authenticate()
    const reason = typeof error.detail === 'string' ? error.detail : '请求失败'
    throw new Error(
      `${reason} · HTTP ${response.status} · ${response.headers.get('X-Request-ID')?.slice(0, 8) || ''}`,
    )
  }
  if (!download) return response.json()
  const a = document.createElement('a')
  const url = URL.createObjectURL(await response.blob())
  a.href = url
  a.download = download + '.json'
  a.click()
  setTimeout(() => URL.revokeObjectURL(url), 2500)
}
function authenticate() {
  modal(
    '工作区认证',
    banner('输入控制面访问令牌，仅在当前页面内存中使用。切换身份会清除当前预览。') +
      field('Bearer Token', 'token', '', 'password', 'autocomplete="off"'),
    'login',
    '切换身份',
  )
}
function draw() {
  if (!state.data) return
  chrome(state)
  $('screen').innerHTML =
    state.data.role === 'viewer' && state.screen !== 'home'
      ? banner('当前身份仅可查看汇总数据。请切换评审身份以访问此页面。', 'orange') +
        btn('auth', '切换身份', 'lock')
      : views[state.screen](state)
  if (state.screen === 'home') drawChart(state.bundle)
}
async function viewAt(at, valid_at = at) {
  state.view = { ...(await api('/view', { scenario: state.scenario, at, valid_at })), at, valid_at }
}
async function navigate(screen, scroll = true) {
  document.body.classList.remove('menu')
  if (!state.data) return
  state.screen = screen
  if (screen === 'context' && state.data.role !== 'viewer' && !state.ctx)
    await loadContext(state, api)
  if (screen === 'time' && state.scenario && !state.view) {
    const c = state.bundle.changes.find((x) => x.delivery === state.tick) || state.bundle.changes[0]
    const at = c?.at || state.scenario.observations[0]?.available_at || state.scenario.fixed[0]
    await viewAt(at)
  }
  if (screen === 'run' && !state.run && state.release) {
    state.run = state.data.runs.find((x) => x.release_id === state.release.id)
  }
  if (screen === 'audit' && state.data.role !== 'viewer') state.data.audit = await api('/audit')
  if (getScreen() !== screen) history.pushState(null, '', '#' + screen)
  draw()
  if (scroll) window.scrollTo(0, 0)
  watch()
}
function useBundle(b, r = null) {
  Object.assign(state, {
    bundle: b,
    scenario: b.scenario,
    release: r,
    run: null,
    view: null,
    tick: null,
    taskId: null,
    rowId: null,
    regraded: null,
    partial: [],
    comparison: null,
  })
}
async function bootstrap(id, screen = getScreen()) {
  state.data = await api('/bootstrap')
  const { scenarios, recipes, releases } = state.data
  if (state.data.role === 'viewer') {
    useBundle({ scenario: null })
    state.bundle = null
    return navigate(screen)
  }
  const s = scenarios.find((s) => s.id === id) || scenarios[0] || recipes[0]
  const r = releases.find((v) => v.scenario_id === s.id && v.status === 'active')
  if (r) {
    const release = await api('/releases/' + escPath(r.id))
    useBundle(release.bundle, r)
  } else useBundle(await api('/preview', { scenario: s }))
  await navigate(screen, false)
}
async function preview(s, spec = state.bundle.spec, redirect, revise = false) {
  const r = state.release
  const b =
    revise && r && r.scenario_id === s.id
      ? await api('/releases/' + escPath(r.id) + '/revise', { scenario: s })
      : await api('/preview', { scenario: s, ...spec })
  useBundle(b)
  close()
  await navigate(redirect || state.screen, false)
  toast(`已重建试卷 · ${b.quality.validated} / ${b.tasks.length} 题通过验证`)
}
async function publish(budget = state.bundle.spec.budget) {
  const r = await api('/releases', { scenario: state.scenario, ...state.bundle.spec, budget })
  const release = await api('/releases/' + escPath(r.id))
  state.data = await api('/bootstrap')
  useBundle(release.bundle, r)
  return r
}
function watch() {
  clearTimeout(pollTimer)
  if (state.screen !== 'run' || !['running', 'queued'].includes(state.run?.status)) return
  pollTimer = setTimeout(async () => {
    if (busy) return watch()
    const run = state.run
    if (!run) return
    try {
      const id = escPath(run.id)
      const current = await api('/runs/' + id)
      if (state.run !== run) return
      const pending = ['running', 'queued'].includes(current.status)
      const partial = current.report ? [] : await api('/runs/' + id + '/checkpoints')
      const data = pending ? state.data : await api('/bootstrap')
      if (state.run !== run || busy) return watch()
      Object.assign(state, { data, run: current, partial })
      draw()
      watch()
    } catch (e) {
      toast(e.message, true)
    }
  }, 650)
}
async function openRun(r) {
  if (r.release_id !== state.release?.id) {
    const release = await api('/releases/' + escPath(r.release_id))
    useBundle(release.bundle, release)
  }
  Object.assign(state, {
    run: r,
    rowId: null,
    regraded: null,
    partial: r.report ? [] : await api('/runs/' + escPath(r.id) + '/checkpoints'),
  })
  close()
  await navigate('run')
}
function launchDialog(only = null) {
  if (state.release && state.release.status !== 'active') throw new Error('请选择生效中的试卷')
  single = only
  launch(state, only)
}
async function act(action, id, target) {
  const { data, scenario: s, bundle: b, release: r, run } = state
  if (Object.hasOwn(routes, action)) return navigate(action)
  switch (action) {
    case 'menu':
      document.body.classList.add('menu')
      return
    case 'close-menu':
      document.body.classList.remove('menu')
      return
    case 'close':
      close()
      return
    case 'auth':
      return authenticate()
    case 'login': {
      const previous = token
      token = val('token')
      let data
      try {
        data = await api('/bootstrap')
      } catch (e) {
        token = previous
        throw e
      }
      close()
      clearTimeout(pollTimer)
      for (const k of Object.keys(state)) delete state[k]
      Object.assign(state, { data, screen: 'home', chosen: 'rule' })
      $('screen').textContent = ''
      return bootstrap(null, 'home')
    }
    case 'ctx-confirm':
    case 'ctx-run':
    case 'ctx-preset':
    case 'ctx-restore':
      await loadContext(state, api, action)
      draw()
      return
    case 'refresh':
      if (state.screen === 'context' && data.role !== 'viewer') {
        await loadContext(state, api, state.ctx?.manual ? 'ctx-confirm' : 'ctx-run')
        draw()
        return
      }
      if (!r && s) {
        state.data = await api('/bootstrap')
        draw()
      } else await bootstrap(s?.id)
      toast('工作区数据已刷新')
      return
    case 'new-scene': {
      modal(
        '新建场景',
        select(
          '合成配方',
          'recipe',
          data.recipes.map((t, i) => [i, t.title + ' · ' + t.family]),
          0,
        ) +
          field(
            '场景名称',
            'new-title',
            data.recipes[0].title + ' · 副本',
            'text',
            'required maxlength="120"',
          ) +
          banner('先生成预览。编辑完毕后可以保存场景或发布试卷。'),
        'apply-recipe',
        '创建预览',
      )
      $('recipe').onchange = () => {
        $('new-title').value = data.recipes[val('recipe')].title + ' · 副本'
      }
      return
    }
    case 'apply-recipe': {
      const source = data.recipes[val('recipe')]
      const draft = {
        ...source,
        id: source.family + '-' + crypto.randomUUID().slice(0, 10),
        title: val('new-title'),
      }
      return preview(draft, {}, 'studio')
    }
    case 'compose': {
      const components = data.components.filter((c, i) => $('comp-' + i).checked).map((c) => c.id)
      if (!components.length) throw new Error('请先选择组件')
      const next = await api('/compose', { scenario: s, components })
      return preview(next, b.spec, null, true)
    }
    case 'save-scene': {
      if (r) return toast('当前场景已经保存')
      const previous = data.scenarios.some((x) => x.id === s.id)
      if (
        previous &&
        data.releases.some((x) => x.scenario_id === s.id && x.status === 'active') &&
        !window.confirm('保存新的场景版本将停止使用原试卷，请重新发布后再运行。继续保存吗？')
      )
        return
      await api('/scenarios', s)
      state.data = await api('/bootstrap')
      draw()
      toast('已保存场景，发布前可以继续编辑')
      return
    }
    case 'edit-scene':
      return editScene(s)
    case 'apply-scene':
      return preview(readScene(s), b.spec, null, true)
    case 'new-event':
    case 'new-correction':
    case 'edit-event':
      selectedIndex = action === 'edit-event' ? Number(id) : -1
      return editEvent(s, selectedIndex, action === 'new-correction')
    case 'apply-event': {
      const next = structuredClone(s)
      const o = readEvent()
      if (selectedIndex < 0) next.observations.push(o)
      else next.observations[selectedIndex] = o
      next.observations.sort((a, b) => a.observed_at.localeCompare(b.observed_at))
      return preview(
        next,
        state.screen === 'lab' ? labSpec(b) : b.spec,
        null,
        state.screen !== 'lab',
      )
    }
    case 'remove-event': {
      const next = structuredClone(s)
      next.observations.splice(Number(id), 1)
      return preview(
        next,
        state.screen === 'lab' ? labSpec(b) : b.spec,
        null,
        state.screen !== 'lab',
      )
    }
    case 'edit-json':
      return modal(
        '编辑完整场景',
        area('合成场景 · JSON', 'scenario-json', JSON.stringify(s, null, 2), 17),
        'apply-json',
        '验证并预览',
      )
    case 'apply-json':
      return preview(JSON.parse(val('scenario-json')), b.spec, null, true)
    case 'validate':
      return preview(s, b.spec, 'tasks', true)
    case 'tick':
      await viewAt(target.dataset.at)
      state.tick = id
      draw()
      return
    case 'query-view':
      await viewAt(fromDate(val('k-at')), fromDate(val('v-at')))
      draw()
      return
    case 'item':
      state.taskId = id
      draw()
      return
    case 'origin':
      state.tick = id
      state.view = null
      return navigate('time')
    case 'review': {
      if (!data.scenarios.some((v) => v.id === s.id)) throw new Error('请先在场景工坊保存此场景')
      const latest = await api('/scenarios/' + escPath(s.id))
      const ordered = (obj) =>
        Array.isArray(obj)
          ? obj.map(ordered)
          : obj && typeof obj === 'object'
            ? Object.fromEntries(
                Object.keys(obj)
                  .sort()
                  .map((k) => [k, ordered(obj[k])]),
              )
            : obj
      if (!latest || JSON.stringify(ordered(s)) !== JSON.stringify(ordered(latest)))
        throw new Error('请先在场景工坊保存此场景，或选择当前版本')
      selectedItem = id
      return modal(
        '复核试题',
        select(
          '决定',
          'review-decision',
          [
            ['reviewed', '已复核'],
            ['reject', '拒绝'],
          ],
          'reviewed',
        ) +
          area('理由', 'review-reason', '') +
          banner('复核记录写入审计链。拒绝试题会撤回包含它的生效试卷，操作无法撤销。', 'orange'),
        'submit-review',
        '提交复核',
      )
    }
    case 'submit-review':
      await api('/reviews', {
        scenario_id: s.id,
        item: selectedItem,
        decision: val('review-decision'),
        reason: val('review-reason'),
      })
      close()
      await bootstrap(s.id)
      toast('复核决定已记录')
      return
    case 'publish':
      await publish()
      await navigate('audit')
      toast('已验证并签名发布')
      return
    case 'launch':
      return launchDialog()
    case 'retry-row':
      state.chosen = run.candidate
      return launchDialog(id)
    case 'start': {
      const candidate = val('candidate'),
        mode = val('mode'),
        budget = readBudget(b)
      if (!r || JSON.stringify(budget) !== JSON.stringify(b.spec.budget)) await publish(budget)
      const result = await api('/runs', {
        release_id: state.release.id,
        candidate,
        mode,
        only: single,
      })
      state.chosen = candidate
      return openRun(result)
    }
    case 'open-run':
      return openRun(await api('/runs/' + escPath(id)))
    case 'history': {
      const runs = await api('/runs?limit=100')
      modal('最近运行', runList(runs, '按启动时间排序'))
      return
    }
    case 'row-origin':
      state.taskId = id
      return navigate('tasks')
    case 'row':
      state.rowId = id
      draw()
      $('judgment')?.scrollIntoView({ block: 'nearest' })
      return
    case 'cancel':
      await api('/runs/' + escPath(id) + '/cancel', {})
      return openRun(await api('/runs/' + escPath(id)))
    case 'replay':
      state.regraded = await api('/runs/' + escPath(id) + '/replay', {})
      draw()
      toast('重判完成，未重复请求考生')
      return
    case 'all-metrics':
      return modal('候选系统指标', code((state.regraded || run.report).metrics))
    case 'register':
      return modal(
        '注册适配器别名',
        field('名称', 'alias', '', 'text', 'required') +
          select('已许可的实现', 'adapter', candidateOptions(data), 'rule'),
        'add-alias',
        '注册',
      )
    case 'add-alias':
      await api('/candidates', { name: val('alias'), adapter: val('adapter') })
      state.data = await api('/bootstrap')
      close()
      toast('已注册，可在启动评测时选择')
      return
    case 'export-run':
      return api('/runs/' + escPath(id) + '/export', undefined, 'evaluation-' + id)
    case 'export-release':
      return api('/releases/' + escPath(id) + '/export', undefined, 'private-release-' + id)
    case 'verify-chain': {
      const ok = (await api('/audit/verify')).valid
      toast(ok ? '审计链完整性校验通过' : '审计链校验失败', !ok)
      return
    }
    case 'manifest': {
      const x = await api('/releases/' + escPath(id))
      modal(
        '签名清单',
        `<div class="stack">${meta([
          ['试卷', esc(x.id)],
          ['状态', status(x.status)],
          ['摘要', esc(x.digest)],
          ['签名', esc(x.signature)],
        ])}
      ${
        detail('生成与预算配置', x.bundle.spec) +
        detail(
          '验证记录',
          x.bundle.tasks.map((t) => ({ id: t.id, validation: t.validation })),
        ) +
        detail('完整发布物', x)
      }</div>`,
      )
      return
    }
    case 'audit-detail':
      return modal('审计记录', code(data.audit[id]))
    case 'withdraw':
    case 'rollback':
      transition = { action, id }
      return modal(
        action === 'withdraw' ? '撤回发布版本' : '回滚发布版本',
        banner(
          (action === 'withdraw'
            ? '撤回后该版本将停止执行，不能重新激活。'
            : '符合当前数据和权限要求的旧版本才能重新激活。') +
            '版本 ' +
            esc(id),
          'orange',
        ),
        'transition',
        '确认操作',
      )
    case 'transition':
      await api('/releases/' + escPath(transition.id) + '/' + transition.action, {})
      close()
      await bootstrap(s.id)
      toast('已更新发布状态')
      return
    case 'diff':
      return modal(
        '版本差异',
        code(
          await api(
            '/releases/compare?left=' + escPath(val('old')) + '&right=' + escPath(val('new')),
          ),
        ),
      )
    case 'reset-recipe': {
      const original = data.recipes.find((v) => v.family === s.family)
      if (!original) throw new Error('这个场景没有内置配方')
      return preview({ ...original, title: s.title, id: s.id }, labSpec(b))
    }
    case 'apply-lab':
    case 'lab-run': {
      state.chosen = val('inject')
      await preview(s, labSpec(b))
      if (action === 'lab-run') launchDialog()
      return
    }
    case 'acceptance':
      state.acceptance = await api('/experiments/acceptance', {})
      draw()
      toast(state.acceptance.passed ? '回归实验通过' : '回归实验失败', !state.acceptance.passed)
      return
    case 'compare':
      state.comparison = await api('/experiments/compare', { scenario: s })
      draw()
      return
    default:
      throw new Error('未知操作')
  }
}
function showError(e) {
  const text = e instanceof Error ? e.message : String(e)
  if ($('popup').open && $('modal-error')) $('modal-error').textContent = text
  else toast(text, true)
  if (!state.data)
    $('screen').innerHTML = empty('无法载入工作区') + btn('auth', '认证后重试', 'lock')
}
async function guarded(fn, button) {
  if (busy) return
  busy = true
  $('screen').setAttribute('aria-busy', 'true')
  $('screen').inert = true
  const old = button?.innerHTML
  if (button) {
    button.disabled = true
    button.innerHTML = '<span class="spinner"></span>处理中'
  }
  try {
    await fn()
  } catch (e) {
    showError(e)
  } finally {
    if (button) {
      button.innerHTML = old
      button.disabled = false
    }
    $('screen').inert = false
    $('screen').setAttribute('aria-busy', 'false')
    busy = false
  }
}
document.addEventListener('click', (event) => {
  const anchor = event.target.closest('a[href^="#"]')
  if (anchor) {
    event.preventDefault()
    return guarded(() => navigate(anchor.hash.slice(1)))
  }
  const target = event.target.closest('[data-act]')
  if (!target) return
  const { act: action, id } = target.dataset
  if (action === 'ctx-section') return changeContext(state.ctx, action, id)
  const slow = [
    'acceptance',
    'compare',
    'publish',
    'replay',
    'compose',
    'validate',
    'save-scene',
    'apply-lab',
    'lab-run',
  ]
  guarded(() => act(action, id, target), slow.includes(action) ? target : null)
})
document.addEventListener('submit', (event) => {
  event.preventDefault()
  guarded(() => act(event.target.dataset.submit), event.submitter)
})
document.addEventListener('input', (event) => {
  if (event.target.matches('#ctx-brief, #ctx-count, #ctx-revoke, #ctx-manual select'))
    markDraft(state.ctx, event.target)
})
document.addEventListener('change', (event) => {
  if (event.target.matches('#ctx-scene, #ctx-variant')) guarded(() => act('ctx-preset'))
  if (event.target.id === 'ctx-compare') changeContext(state.ctx, 'ctx-compare', event.target.value)
  if (event.target.id === 'scene') guarded(() => bootstrap(event.target.value))
  if (event.target.id === 'pick-run') guarded(() => act('open-run', event.target.value))
  if (event.target.id === 'inject') state.chosen = event.target.value
})
window.addEventListener('hashchange', () => guarded(() => navigate(getScreen())))
window.addEventListener('resize', () => drawChart(state.bundle))
guarded(() => bootstrap())
