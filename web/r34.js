'use strict';

(() => {
  const $ = id => document.getElementById(id);
  const reasons = {replan_required:'依据或授权已变化', simulation_only:'仅用于模拟', plan_mismatch:'评测版本已变化'};
  const sources = {form:'订单表单', profile:'个人档案', scale:'称重记录'};
  const status = {ready:'评测就绪', clarify:'等待补充', blocked:'已拦截',
    abstain:'暂停交付', needs_consent:'等待授权或确认'};
  const changes = {unchanged:'不变', expanded:'扩大', narrowed:'收窄', changed:'变更', unknown:'待核定'};
  const actions = {demo:'新建模拟订单', next:'推进事件', 'queue-demo':'模拟候选入队',
    verify:'确认复核', create:'创建订单', advance:'更新依据', queue:'提交候选',
    publish:'应用商家配置', close:'关闭订单'};
  const queueState = {empty:'暂无候选', queued:'待复核', verified:'已复核', invalidated:'已失效'};
  const tones = {ready:'green', verified:'green', queued:'amber', invalidated:'red',
    blocked:'red', abstain:'red', clarify:'amber', needs_consent:'amber',
    给:'green', 禁止:'red', 未授权:'red', 待确认:'amber', 待授权:'amber', 过期:'amber', 缺:'amber', 冲突:'amber'};
  const fmt = t => ({给:'可用', 无:'暂无值', 缺:'缺失'})[t] || t;
  const stamp = t => String(t).replace('T',' ').slice(0,16);
  const recent = new Map();
  const pending = new Map();
  let token = '', active = null, examples = [], selected = '', busy = false;
  let current = readHash();

  function node(tag, text, cls) {
    const el = document.createElement(tag);
    if (text != null) el.textContent = text;
    if (cls) el.className = cls;
    return el;
  }
  function row(cls, ...elements) {
    const el = node('div', null, cls);
    el.append(...elements);
    return el;
  }
  function pill(text, key) {
    return node('span', text, 'tag ' + (tones[key] || 'gray'));
  }
  const note = t => node('p', t, 'note');
  function message(text = '', cls = 'green') {
    $('message').hidden = !text;
    $('message').textContent = text;
    $('message').className = cls;
  }
  function auth(open) {
    $('credentials').hidden = !open;
    $('access').setAttribute('aria-expanded', String(open));
    if (!open) $('token').value = '';
  }
  function validID(x) {
    return typeof x === 'string' && /^[\p{L}\p{N}_-][\p{L}\p{N}_.-]{0,95}$/u.test(x);
  }
  function readHash() {
    const v = new URLSearchParams(location.hash.slice(1)).get('order');
    return validID(v) ? v : '';
  }
  function remember(id) {
    current = id;
    history.replaceState(null, '', location.pathname + (id ? '#order=' + encodeURIComponent(id) : ''));
  }
  async function api(route, body) {
    const headers = {Accept:'application/json'};
    if (token) headers.Authorization = 'Bearer ' + token;
    const init = {headers, method:'GET', mode:'same-origin', redirect:'error',
      credentials:'omit', cache:'no-store', signal:AbortSignal.timeout(20000)};
    let key;
    if (body) {
      init.method = 'POST';
      init.body = JSON.stringify(body);
      headers['Content-Type'] = 'application/json';
      key = route + '|' + init.body;
      if (!pending.has(key)) pending.set(key, crypto.randomUUID());
      headers['Idempotency-Key'] = pending.get(key);
    }
    const response = await fetch('/api/r34' + route, init);
    if (!response.ok) {
      if (response.status < 500) pending.delete(key);
      const err = new Error('request');
      err.status = response.status;
      throw err;
    }
    const value = await response.json();
    pending.delete(key);
    return value;
  }
  function controls() {
    $('workspace').hidden = !active;
    $('empty').hidden = !!active;
    $('order-picker').hidden = !recent.size;
    for (const id of ['connect','clear','orders','refresh','access','token']) $(id).disabled = busy;
    for (const b of $('scenarios').children) b.disabled = busy;
    $('create').disabled = busy || !selected;
    $('advance').disabled = busy || !active?.case_id || active.index + 1 >= active.total;
    $('evaluate').disabled = busy || !active?.case_id || active.status !== 'ready' || active.queue.status === 'queued';
    $('verify').hidden = active?.queue.status !== 'queued';
    $('verify').disabled = busy || $('verify').hidden;
    $('workspace').setAttribute('aria-busy', String(busy));
  }
  async function run(fn) {
    if (busy) return;
    busy = true;
    controls();
    message();
    try {
      await fn();
    } catch (err) {
      const code = err.status;
      if (code === 409 && current) {
        try {
          await load(current);
          message('操作未生效。已重新读取最新版本，请核对订单后再操作。','amber');
        } catch {
          active = null;
          message('版本冲突，重新读取失败。请刷新订单。','red');
        }
      } else if (code === 401 || code === 403) {
        active = null;
        $('connection').textContent = '需要授权';
        auth(true);
        message(code === 401 ? '请提供有效的访问令牌。' : '当前身份无权执行此操作，请核对访问权限。','red');
      } else if (code === 404) {
        active = null;
        message('未找到此订单或接口。请核对地址，或选择案例新建订单。','red');
      } else {
        message(code ? '服务未完成请求（HTTP ' + code + '）。请刷新后检查。' :
          '无法确认请求结果。请检查连接并刷新订单，重复相同请求时会复用本页的请求标识。','red');
      }
    } finally {
      busy = false;
      controls();
    }
  }
  function choose(id) {
    const item = examples.find(c=>c.id === id);
    selected = item?.id || '';
    $('summary').textContent = item?.summary || '当前没有可用案例。';
    for (const b of $('scenarios').children) {
      b.setAttribute('aria-pressed', String(b.dataset.id === selected));
    }
    controls();
  }
  async function boot() {
    const data = await api('/examples');
    examples = data.examples;
    $('connection').textContent = token ? '已连接 · 会话令牌' : '已连接 · 本机演示';
    $('scenarios').replaceChildren();
    examples.forEach((c,i)=>{
      const b = node('button');
      b.append(node('span', String(i+1).padStart(2,'0'), 'mono'), node('span', c.title));
      b.dataset.id = c.id;
      b.onclick = () => choose(c.id);
      $('scenarios').append(b);
    });
    choose(selected || examples[0]?.id);
    if (current) await load(current);
  }
  async function load(id) {
    if (!validID(id)) throw new Error('invalid order');
    const v = await api('/orders/' + encodeURIComponent(id));
    if (v.order !== id || !v.queue || !Number.isInteger(v.revision)) throw new Error('invalid order response');
    active = v;
    remember(id);
    recent.set(id, v.title || '联调订单');
    $('orders').replaceChildren(...Array.from(recent, ([key,label])=>new Option(label+' · '+key.slice(0,10),key)));
    $('orders').value = id;
    if (v.case_id) choose(v.case_id);
    render(v);
  }
  async function submit(action) {
    const create = action === 'demo';
    const route = create ? '/demo/' + encodeURIComponent(selected) :
      '/orders/' + encodeURIComponent(active.order) + '/' + action;
    const receipt = await api(route, create ? {} : {revision:active.revision});
    if (!validID(receipt.order)) throw new Error('invalid receipt');
    remember(receipt.order);
    active = null;
    try {
      await load(receipt.order);
    } catch {
      message('操作已记录，未能读取新版本。请刷新订单，勿重复新建。','amber');
      return;
    }
    const text = action === 'verify' ? '复核已记录，未向外部派发。' :
      action === 'queue-demo' ? '候选评测已记录，请查看候选处置。' :
      action === 'next' ? '已应用下一事件。' : '模拟订单已创建。';
    message(text + '  订单版本 R' + receipt.revision);
  }
  function render(v) {
    const lookup = k => v.fields.find(f=>f.key === k)?.label || k;
    const usable = Object.keys(v.eligible);
    const q = v.queue.status;
    const requiredIssues = (v.issues || []).filter(i=>i.required);
    let stateText = status[v.status] || v.status;
    if (v.status === 'needs_consent') {
      if (!requiredIssues.some(i=>i.reason === '待授权')) stateText='等待本单确认';
      else if (!requiredIssues.some(i=>i.reason === '待确认')) stateText='等待用户授权';
    }
    const banner = row('row',node('small',(v.title || '联调订单')+'　/　R'+v.revision),
      pill(stateText, v.status), node('small',v.trigger));
    $('headline').replaceChildren(banner, node('h2',v.event || '当前订单'),
      node('p',[stamp(v.at), '商家 '+v.version, '用户授权 '+(v.consented || '暂无')].join('　 ·　 ')));
    $('progress').textContent = v.case_id ? '时刻 '+(v.index+1)+' / '+v.total : '外部来源订单';
    $('advance').hidden = !v.case_id;
    $('advance').textContent = v.index+1 < v.total ? '推进下一事件 →' : '事件已全部应用';
    const required = v.fields.filter(f=>f.need === '必须');
    const met = required.filter(f=>f.state === '给').length;
    $('counts').textContent = '可用 '+usable.length+' 项 · 必需项已满足 '+met+' / '+required.length;
    const head = row('field label', ...['字段','需求','索取范围','状态','可用值'].map(t=>node('span',t)));
    $('matrix').replaceChildren(head);
    for (const f of v.fields) {
      const name = node('div');
      name.append(node('b',f.label),node('small',f.tier));
      const value = node('div');
      const ok = f.state==='给' && Object.hasOwn(v.eligible,f.key);
      value.append(node('span',ok ? v.eligible[f.key] : '—'));
      if (ok && f.source) value.append(node('small',sources[f.source] || f.source));
      $('matrix').append(row('field', name, node('span',f.need),
        node('span',v.consented ? changes[f.change] || f.change : '未授权'),
        pill(fmt(f.state),f.state),value));
    }
    const delta = row('box');
    const updated = usable.filter(k=>!v.retained.includes(k) && !v.added.includes(k));
    for (const [title,keys] of [['保留',v.retained],['新增',v.added],['更新',updated],['移除',v.removed]]) {
      if (keys?.length) delta.append(row('',node('b',title),node('span',keys.map(lookup).join('、'))));
    }
    if (!delta.children.length) delta.append(note('本次没有可用字段增减。'));
    if (v.rules?.length) delta.append(row('',node('b','触发规则'),node('span',v.rules.join('、'))));
    $('delta').replaceChildren(delta);
    const list = node('dl');
    for (const [key,val] of [['订单编号',v.order],['版本', 'R'+v.revision],['评测时刻',v.at],
      ['商家版本',v.version],['授权版本',v.consented || '暂无'],['引擎动作',v.trigger]]) {
      list.append(row('',node('dt',key),node('dd',val,'mono')));
    }
    $('trace-body').replaceChildren(list,note('索取范围比较当前商家版本与已获授权版本。保留表示值与依据均未变化，更新表示同一可用字段的值或依据变化。'));
    $('history').replaceChildren();
    for (const h of v.history) {
      const time = node('time',String(h.at).replace('T',' ').slice(0,19));
      time.title = h.at;
      $('history').append(row('log',node('b','R'+h.revision),node('span',actions[h.action] || h.action),
        time, pill(h.revision===v.revision ? '当前' : '历史',h.revision===v.revision ? 'ready':'gray')));
    }
    const body = $('candidate-body');
    body.replaceChildren();
    const ready = v.status === 'ready';
    const canQueue = ready && q !== 'queued';
    const summary = q === 'queued' ? '本版候选已入队' : canQueue ? '可提交候选' : '暂不可提交候选';
    const info = q === 'queued' ? '请先复核待处理候选，或推进事件重新检查其有效性。' :
      canQueue ? '当前必需项已满足。候选需通过评测，再由评审人复核。' :
      '保留可用字段，暂不生成整包。推进事件后重新检查。';
    body.append(row('box',node('b',summary),node('p',info)));
    for (const i of (v.issues || [])) {
      body.append(note(lookup(i.field)+'（'+(i.required?'必需':'可选')+'） · '+i.reason+'，'+i.action));
    }
    if (!v.case_id) body.append(note('此订单不支持生成模拟候选。'));
    $('evaluate').hidden = !v.case_id;
    $('pending').className = 'tag ' + (tones[q] || 'gray');
    $('pending').textContent = queueState[q] || '未知';
    const explanation = {queued:'可立即确认复核，也可先推进事件，观察旧候选是否仍然有效。',
      expired:'候选已过期。', empty:'当前无待处理候选。提交评测后，可在此复核。',
      invalidated:'先前的候选已失效。请依据最新的字段范围重新评测。',
      verified:'复核已完成。记录仅供本地模拟，不会向外部派发。'};
    $('queue').replaceChildren(node('p',explanation[q] || '请刷新订单确认状态。'));
    if (v.queue.reason) $('queue').append(note('原因　'+(reasons[v.queue.reason] || v.queue.reason)));
  }
  function resetConnection(next) {
    token = next;
    auth(false);
    recent.clear();
    pending.clear();
    examples = [];
    selected = '';
    active = null;
    $('orders').replaceChildren();
    for (const id of ['scenarios','headline','matrix','delta','candidate-body','trace-body','history','queue']) {
      $(id).replaceChildren();
    }
    $('summary').textContent = '正在读取案例…';
    $('connection').textContent = '连接中';
    run(boot);
  }
  $('access').onclick = () => auth($('credentials').hidden);
  $('connect').onclick = () => resetConnection($('token').value.trim());
  $('clear').onclick = () => resetConnection('');
  $('token').onkeydown = e => { if (e.key === 'Enter') $('connect').click(); };
  $('refresh').onclick = () => run(current && examples.length ? () => load(current) : boot);
  $('orders').onchange = () => {
    const id = $('orders').value;
    run(async () => {try {await load(id);} finally {$('orders').value = current;}});
  };
  for (const [id,action] of [['create','demo'],['advance','next'],['evaluate','queue-demo'],['verify','verify']]) {
    $(id).onclick = () => run(() => submit(action));
  }
  run(boot);
})();
