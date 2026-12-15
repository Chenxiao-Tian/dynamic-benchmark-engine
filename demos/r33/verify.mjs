import {readFileSync as read,writeFileSync as write} from 'node:fs'
import assert from 'node:assert/strict'
const parse=n=>JSON.parse(read('dist/'+n+'.json','utf8'))
const cases=parse('scenario'),lab=parse('lab'),results={}
const talk={fitness:'这次训练会按以下条件安排。',meeting:'这次会议的安排如下。',shopping:'将按以下条件筛选商品。',ride:'本次出行已参考以下信息。',breakfast:'本次早餐配送会参考以下要求。'}
function extract(s,key,r,order){
 const info=cases[s]
 let message=talk[s]
 const visible=['ready','shadow'].includes(r.status)
 if(!visible){
  assert.deepEqual(r.preview,{})
  message=r.status==='unchanged'?'没有新的变化，沿用上次安排。':r.status==='blocked'||key.includes('.revoke.')?'授权已撤回，本次安排已暂停。':key.includes('.expired.')?'之前的信息已过期，请确认后再继续。':'暂时无法确定本次安排，请先补充必要信息。'
 }
 const fields=order.filter(k=>Object.hasOwn(r.preview,k)).map(k=>[info.labels[k],r.preview[k]+(k==='minutes'?' 分钟':'')])
 assert.equal(fields.length,Object.keys(r.preview).length)
 assert.equal(fields.length>0,visible)
 assert.ok(fields.every(([k,v])=>k&&v&&!v.includes('undefined')))
 assert.ok(!results[key])
 results[key]={name:info.name,message,fields}
}
for(const [s,info] of Object.entries(cases)){
 assert.equal(Object.keys(info.rows).length,24)
 for(const [k,r] of Object.entries(info.rows)){
  assert.ok(r.total>=r.eligible&&r.generated>=r.admitted)
  if(k.endsWith('-1'))assert.deepEqual(r.preview,{})
  extract(s,s+'.'+k.split('-').join('.'),r,[...r.required,...r.optional])
 }
}
for(const [key,r] of Object.entries(lab)){
 const [s,c,d,l]=key.split('.')
 assert.equal(r.methods.length,3);assert.equal(r.methods[1].score,r.methods[2].score)
 assert.ok(r.forbidden.every(k=>!Object.hasOwn(r.preview,k)))
 assert.ok(Object.keys(r.preview).length<=+c)
 if(l==='1'||+c<2)assert.deepEqual(r.preview,{})
 extract(s,key,r,[...r.required,...r.methods[2].optional])
}
assert.equal(Object.keys(results).length,360)
const file=JSON.stringify(results)
assert.doesNotMatch(file,/候选|试卷|评分|Context|Benchmark|授权范围|凭证|哈希|核验预算|undefined/)
if(process.argv.includes('--build'))write('dist/results.json',file)
assert.equal(read('dist/results.json','utf8'),file)
assert.doesNotMatch(read('dist/user.mjs','utf8'),/scenario\.json|lab\.json|app\.mjs/)
console.log('Validated 120 trigger and 240 selection replays with result-only views.')
