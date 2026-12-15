// Only these synthetic choices are submitted. No portal state is loaded.
const $ = id => document.getElementById(id)
const prompts = {
  fitness: {
    base:'请帮我安排今天的力量训练。',
    update:'今天时间少了，请缩短本次训练。',
    switch:'今天想在家安静地独自训练，请调整计划。',
  },
  ride: {
    base:'请安排今天中午的出行。',
    update:'上车地点变了，请更新这次出行安排。',
    switch:'这次请优先核对车型、行李和乘车人数。',
  },
  breakfast: {
    base:'请帮我安排早餐配送。',
    update:'收餐地点变了，请更新这次配送安排。',
    switch:'请重新确认预算、口味和取餐方式。',
  },
  shopping: {
    base:'想买一双跑鞋，请按我的要求筛选。',
    update:'鞋码变了，请按新的尺码筛选。',
    switch:'这次更关注退换条件、到货时间和鞋楦。',
  },
  meeting: {
    base:'请帮我确认这次会议的安排。',
    update:'开会地点变了，请更新会议安排。',
    switch:'请优先确认主持人、会议方式和议程。',
  },
}
const shared = {
  revoke:'我撤回了部分信息的使用授权，请按现在的授权范围处理。',
  expired:'先前确认的信息已过期，请帮我核对是否需要更新。',
  noise:'这条请求之前已经提交过了，请不要重复安排。',
}
let previous, pending = false

function reset() {
  previous = null
  $('brief').textContent = shared[$('variant').value] ?? prompts[$('scene').value][$('variant').value]
  $('status').textContent = '提交请求后，回复会显示在这里。'
  $('message').textContent = ''
  $('message').hidden = $('retry').hidden = true
  $('send').disabled = false
  $('send').textContent = '提交请求'
}

async function send(event) {
  event.preventDefault()
  if (pending) return
  pending = true
  previous ??= {scene:$('scene').value,variant:$('variant').value,token:crypto.randomUUID()}
  $('send').disabled = $('scene').disabled = $('variant').disabled = true
  $('message').hidden = $('retry').hidden = true
  $('send').textContent = '处理中…'
  $('status').textContent = '正在确认本次请求…'
  try {
    const response = await fetch('/api/r3/consume',{
      method:'POST',headers:{'Content-Type':'application/json'},cache:'no-store',
      body:JSON.stringify(previous),signal:AbortSignal.timeout(15000),
    })
    if (!response.ok) throw new Error(String(response.status))
    const reply = await response.json()
    if (typeof reply.message !== 'string' || !reply.message.trim() || Object.keys(reply).length !== 1)
      throw new Error('unexpected response')
    $('status').textContent = ''
    $('message').textContent = reply.message
    $('message').hidden = false
    $('send').textContent = '已提交'
  } catch (error) {
    const denied = error.message === '403'
    $('status').textContent = denied ? '当前身份无法使用此服务，请返回入口重新选择。' :
      '暂时无法确认处理结果。可重试查询同一请求。'
    $('retry').hidden = denied
    $('send').textContent = '未确认'
  } finally {
    pending = false
    $('scene').disabled = $('variant').disabled = false
  }
}

$('request').onsubmit = send
$('retry').onclick = send
$('scene').onchange = $('variant').onchange = reset
reset()
