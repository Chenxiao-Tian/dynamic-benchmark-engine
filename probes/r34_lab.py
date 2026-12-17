"""Generate a standalone, read-only replay from synthetic R3.4 case output."""

from __future__ import annotations

import argparse
import base64
import hashlib
import json
from pathlib import Path
from typing import Any

PAGE = """<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; script-src 'sha256-__HASH__'; style-src 'unsafe-inline'; base-uri 'none'; form-action 'none'">
<title>双侧动态评测 · Dynamic Benchmark Engine R3.4</title>
<style>
:root{--ink:#142f33;--sub:#526a6d;--line:#d7e1de;--teal:#006553;--mint:#e4f4ef;--bg:#f5f7f5;--amber:#854000;--cream:#fff2dc;--red:#963633;--rose:#fbe9e6;--radius:14px}
*{box-sizing:border-box}
body{margin:0;color:var(--ink);background:var(--bg);font:14px/1.6 system-ui,"PingFang SC","Noto Sans CJK SC","Microsoft YaHei",sans-serif;font-variant-numeric:tabular-nums;overflow-wrap:anywhere}
h1,h2,h3,p,dl,dd{margin:0}h1{font-size:clamp(25px,3.6vw,34px);letter-spacing:-.04em;line-height:1.4}h2{font-size:18px}h3{font-size:15px}
main,.bar{width:min(1160px,94%);margin:auto}.row{display:flex;align-items:center;gap:12px;flex-wrap:wrap}.spread{justify-content:space-between}
header{background:#fff;border-bottom:1px solid var(--line)}.bar{min-height:62px;padding:10px 0}
.brand{display:flex;align-items:center;gap:10px;font-size:15px;letter-spacing:-.03em}.brand svg{color:var(--teal);width:29px}
small,.note,footer,dt{color:var(--sub);font-size:13px}.code,code{font-family:ui-monospace,Consolas,monospace;font-size:12px;letter-spacing:.01em}
.intro{margin:23px 0 16px}.intro p{margin-top:4px}.intro label{display:flex;gap:10px;align-items:center;font-size:13px;font-weight:600;max-width:100%}
button,select{cursor:pointer;color:inherit;font:inherit;border:1px solid var(--line);background:#fff;border-radius:9px;min-width:0}
button,select{padding:8px 12px}select{max-width:360px;font-size:15px}button:hover:enabled,select:hover{border-color:var(--teal)}
button:focus-visible,select:focus-visible,summary:focus-visible{outline:3px solid #ce7b10;outline-offset:2px}
button:disabled{cursor:default;opacity:.45}
.tag{display:inline-flex;align-items:center;font-weight:600;line-height:1.6;padding:3px 9px;background:#edf2f1;border-radius:7px;font-size:12px;color:#486064}
.good{color:var(--teal);background:var(--mint)}.wait{color:var(--amber);background:var(--cream)}.stop{color:var(--red);background:var(--rose)}
#rail{display:flex;align-items:stretch;gap:7px;overflow-x:auto;padding:5px 5px 9px;margin:0 -5px;scroll-snap-type:x proximity}
#rail button{flex:1 0 146px;scroll-snap-align:start;display:grid;align-content:start;gap:4px;text-align:left;line-height:1.45;padding:11px 13px;background:#fff}
#rail button[aria-pressed=true]{background:#e2f2eb;border-color:var(--teal);box-shadow:inset 0 0 0 1px var(--teal);color:#00513f}
#rail button small{font-size:12px}#rail button b{font-size:14px;text-wrap:balance}
#rail .time{display:flex;align-items:center;gap:6px;color:var(--sub);font-size:12px}
.dot{height:7px;width:7px;border-radius:50%;background:currentColor;flex:none}
.hero{background:#12353a;color:white;border-radius:var(--radius);margin:6px 0 16px;display:grid;grid-template-columns:1fr auto;gap:24px;align-items:center;padding:20px 25px}
.hero h2{font-size:23px;line-height:1.45;margin:4px 0}.hero p{font-size:14px;color:#e2eeea}.hero small{color:#b7d7d2}
.hero .tag.good{background:#a4e4c5;color:#064a3e}.hero .tag.wait{background:#f7dcad;color:#6b3607}
.stats{display:flex;gap:23px}.stat{padding-left:21px;border-left:1px solid #446166}.stat strong{display:block;color:white;font-size:26px;line-height:1.4;letter-spacing:-.02em}
.grid{display:grid;grid-template-columns:minmax(0,1.85fr) minmax(310px,1fr);gap:15px;align-items:start}
section,aside,details{border:1px solid var(--line);background:#fff;border-radius:var(--radius);padding:20px;min-width:0}
#matrix{margin:10px -8px 8px}.line{display:grid;width:100%;grid-template-columns:1.25fr .76fr 1fr 1fr 1.06fr;align-items:center;gap:7px;text-align:left;padding:11px 9px;border-radius:0;border:0;border-bottom:1px solid #e7ecea}
.line>span{min-width:0}.head{font-size:12px;color:var(--sub);font-weight:500;padding:8px 9px}
.line[aria-pressed=true]{background:#eaf5f0;box-shadow:inset 3px 0 var(--teal)}.line:hover{background:#f3f8f6}
.line .tag{justify-self:start}.line span:first-child{font-weight:600}.line .dim{color:var(--sub)}
.accent{color:var(--teal)}.warn{color:var(--amber)}.muted{color:var(--sub)}
.key{color:var(--teal);font-size:12px;font-weight:700;letter-spacing:.06em;margin-bottom:7px}.detailtitle{margin-bottom:12px;gap:5px}
.explain{background:#f1f6f4;padding:13px 14px;border-radius:9px;margin:13px 0 16px;line-height:1.8}
dl>div{display:grid;grid-template-columns:83px 1fr;gap:10px;padding:7px 0;border-bottom:1px solid #ecf0ee}dd{font-size:13px}
#history{margin:15px 0 0;display:flex;gap:5px;flex-wrap:wrap}#history button{font-size:12px;padding:5px 8px}#history button[aria-pressed=true]{color:white;background:var(--teal)}
#delta{background:#f4f7f6;border-radius:10px;padding:12px 14px;margin-top:16px}
#delta>div{display:flex;gap:8px 26px;flex-wrap:wrap;color:var(--sub);font-size:13px;margin-top:5px}
#delta h3{font-size:14px}#delta b{color:var(--ink);font-weight:600}
.footnote{font-size:12px;line-height:1.7;margin-top:12px;color:var(--sub)}details{margin-top:15px;padding:15px 20px}summary{font-weight:600;cursor:pointer}details p{margin-top:10px}
footer{padding:20px 0 27px;font-size:12px}
@media(max-width:960px){.grid{grid-template-columns:1fr}.hero{grid-template-columns:1fr;gap:16px}.stat{padding-left:15px}.stats{gap:30px}.stat:first-child{padding:0;border:0}}
@media(max-width:650px){main,.bar{width:calc(100% - 28px)}.bar{min-height:54px}.brand{font-size:14px;gap:7px}.brand svg{width:23px}.bar small{display:none}
.intro{margin:16px 0 10px;gap:10px}.intro label{display:block;width:100%}.intro select{display:block;width:100%;max-width:100%;font-size:16px;padding:9px;margin-top:3px}
.hero,section,aside,details{padding:15px}.hero{gap:13px}.hero h2{font-size:21px}.stat strong{font-size:22px}.stat small{font-size:12px}.stats{gap:15px}
#rail button{flex-basis:149px}.line{font-size:12px;padding:10px 6px;gap:4px;grid-template-columns:1.22fr .7fr .95fr 1fr .91fr}.line .tag{font-size:11px;padding:3px 4px}
.line.head{font-size:11px}.note{font-size:12px}.grid .row>small{font-size:12px}.tag{font-size:11px}#matrix{margin:10px -7px}.row{gap:8px}
}
</style></head>
<body>
<header><div class="bar row spread">
<strong class="brand"><svg viewBox="0 0 32 32" fill="none" stroke="currentColor" stroke-width="3" aria-hidden="true"><path d="M3 9l13-6 13 6-13 6zM3 16l13 6 13-6M3 23l13 6 13-6"/></svg>Dynamic Benchmark Engine <span class="tag good code">R3.4</span></strong>
<small>内部评审　 /　合成数据　 /　离线回放</small>
</div></header>
<main>
<div class="intro row spread">
<div><h1>双侧动态评测</h1><p class="note">逐时刻核对商家需求、用户授权与整包预览。所有决策仅供模拟。</p></div>
<label>选择案例<select id="scenario"></select></label>
</div>
<div class="row spread"><div id="caption" class="note"></div><div class="row">
<button id="prev">上一刻</button><span class="code" id="counter"></span><button id="next">下一刻</button></div></div>
<nav id="rail" aria-label="检查时刻"></nav>
<div id="decision" class="hero" aria-live="polite"></div>
<div class="grid">
<section><div class="row spread"><h2>字段判定</h2><small>选择一行查看依据</small></div>
<div id="matrix"></div><p class="footnote" id="summary"></p><div id="delta"></div></section>
<aside id="detail" aria-live="polite"></aside>
</div>
<details><summary>如何阅读这组结果</summary>
<p>商家需求决定本次要哪些字段。授权范围以用户已经同意的版本为准。如果新版放宽了索取条件，旧字段也可能需要重新授权。即使是同一个字段，知道其值也不能代替授权。</p>
<p>字段可用表示该字段通过当前检查。当必需字段还在等待授权、确认或补充时，其他可用字段可以保留，但整包预览为空。可选字段单独缺失不会阻止整包就绪。</p>
<p>本页展示已计算的合成案例。切换时刻或字段只改变观察视角，不会提交订单或发送数据。</p>
</details>
<footer>Dynamic Benchmark Engine　 /　 R3.4　 ·　 仅供内部评测，未连接商家或用户。</footer>
</main>
<script type="application/json" id="records">__DATA__</script>
<script>__JS__</script>
</body></html>"""


SCRIPT = r"""
'use strict';
const $=id=>document.getElementById(id);
const cases=JSON.parse($('records').textContent);
const statuses={ready:'整包就绪',clarify:'需要补充信息',abstain:'暂停交付',needs_consent:'等待用户授权或确认',blocked:'整包已拦截'};
const changes={unchanged:'不变',expanded:'扩大',narrowed:'收窄',changed:'变更',unknown:'待核定'};
const stateLabel={'给':'可用','缺':'缺失','无':'暂无值','本人未提供':'未提供'};
const why={
  '给':'通过需求、授权和事实检查，当前可用。',
  '禁止':'当前规则禁止提供该字段。',
  '不需要':'当前需求未包含这个字段，不向商家提供。',
  '未授权':'该字段当前没有有效授权，不参与规则判断。',
  '过期':'有效期已结束，需要更新原始信息。',
  '缺':'当前缺少有效记录，需要向用户核实。',
  '无':'没有有效记录，跳过这项可选信息。',
  '本人未提供':'本人尚未提供有效记录，不能推断其值。',
  '待确认':'字段授权已满足，仍需用户在本单确认。',
  '冲突':'现有记录存在冲突，先核实再使用。'
};
const risk=t=>({ready:'good',clarify:'wait',needs_consent:'wait'})[t]||'stop';
const fmt=t=>stateLabel[t]||t;
const shade=t=>t==='给'?'good':['待授权','待确认','缺','过期','冲突'].includes(t)?'wait':['禁止','未授权'].includes(t)?'stop':'';
const time=t=>t.slice(11,16), stamp=t=>t.slice(5,10)+' '+time(t);
function statusName(s){
  if(s.status==='needs_consent'){
    const states=s.fields.filter(f=>f.need==='必须').map(f=>f.state);
    if(!states.includes('待授权'))return '等待本单确认';
    if(!states.includes('待确认'))return '等待用户授权';
  }
  return statuses[s.status];
}
function node(tag,txt,cls=''){
  const el=document.createElement(tag);
  if(txt!=null)el.textContent=txt;
  el.className=cls;
  return el;
}
function wrap(cls,...children){
  const el=node('div',null,cls);el.append(...children);return el;
}
function button(cls,pressed,fn,...children){
  const el=node('button',null,cls);
  el.setAttribute('aria-pressed',String(pressed));el.onclick=fn;el.append(...children);return el;
}
function showChanges(s,prev){
  const title=prev?'与上一时刻对比　'+time(prev.at)+' → '+time(s.at):'初始状态';
  const delta=wrap('');
  function add(k,v){
    const label=node('span',null);label.append(node('b',k+'　'),node('span',v));delta.append(label);
  }
  if(prev){
    if(prev.version!==s.version)add('商家版本',prev.version+' → '+s.version);
    if(prev.consented!==s.consented)add('用户授权',(prev.consented||'无')+' → '+(s.consented||'无'));
    for(const f of s.fields){
      const p=prev.fields.find(x=>x.key===f.key);
      if(!p)continue;
      if(p.state!==f.state)add(f.label,fmt(p.state)+' → '+fmt(f.state));
      else if(p.need!==f.need)add(f.label,p.need+' → '+f.need);
      else if(s.eligible[f.key]!==prev.eligible[f.key])add(f.label,'字段值更新');
    }
    const retained=s.fields.filter(f=>Object.hasOwn(s.eligible,f.key)&&s.eligible[f.key]===prev.eligible[f.key]);
    if(!delta.children.length)add('字段','需求、可用性与可用值相同');
    if(retained.length)add('仍可沿用',retained.map(f=>f.label).join('、'));
  }else{
    add('必需项',s.fields.filter(f=>f.need==='必须').map(f=>f.label).join('、')||'无');
    add('可选项',s.fields.filter(f=>f.need==='可选').map(f=>f.label).join('、')||'无');
  }
  $('delta').replaceChildren(node('h3',title),delta);
}
function focusField(s){
  return (s.fields.find(f=>f.need==='必须'&&f.state!=='给')||
          s.fields.find(f=>f.change!=='unchanged')||
          s.fields.find(f=>['待确认','未授权','过期'].includes(f.state))||s.fields[0]).key;
}
let selected,step,field;
function showScenario(i){
  selected=cases[i];$('scenario').value=String(i);
  $('caption').textContent=selected.summary;
  $('rail').replaceChildren();
  selected.steps.forEach((s,j)=>{
    const mark=wrap('time',node('i','','dot '+risk(s.status)),node('span',stamp(s.at)+' · '+s.version));
    const b=button('',false,()=>go(j),mark,node('b',s.event));
    b.title=s.at+' · '+statuses[s.status];$('rail').append(b);
  });
  field=null;
  const interesting=selected.steps.findIndex(s=>s.fields.some(f=>f.change==='expanded'&&f.state==='待授权')||s.status==='needs_consent');
  go(interesting<0?0:interesting);
}
function go(j){
  step=j;
  const s=selected.steps[j];
  const D=$('rail');
  Array.from(D.children).forEach((b,i)=>b.setAttribute('aria-pressed',String(i===j)));
  const r=D.children[j].getBoundingClientRect(),box=D.getBoundingClientRect();
  if(r.left<box.left||r.right>box.right)D.scrollLeft+=r.left-box.left-(box.width-r.width)/2;
  $('prev').disabled=j===0;$('next').disabled=j===selected.steps.length-1;
  $('counter').textContent=(j+1)+' / '+selected.steps.length;
  const blocked=s.fields.filter(f=>f.need==='必须'&&f.state!=='给');
  const summary=blocked.length?'必需项尚未满足　'+blocked.map(f=>f.label+'（'+fmt(f.state)+'）').join('、')
       :s.status==='ready'?'必需项已满足，整包预览包含通过检查的字段。':'本次未生成整包预览。';
  const version=wrap('row',node('small','商家版本 '+s.version+'　 /　 用户授权 '+(s.consented||'尚未授权')),node('span',s.trigger,'tag '+risk(s.status)));
  const left=wrap('',version,node('h2',statusName(s)),node('p',summary));
  const stats=wrap('stats');
  const measures=[['商家需要',s.fields.filter(f=>['必须','可选'].includes(f.need)).length],
                  ['字段可用',Object.keys(s.eligible).length],['整包预览',Object.keys(s.packet).length]];
  measures.forEach(([k,v])=>stats.append(wrap('stat',node('small',k),node('strong',v))));
  $('decision').replaceChildren(left,stats);
  const head=wrap('line head',...['字段','需求','索取范围¹','状态','预览值'].map(t=>node('span',t)));
  $('matrix').replaceChildren(head);
  s.fields.forEach(f=>{
    const value=Object.hasOwn(s.packet,f.key)?s.packet[f.key]:'—';
    const change=['expanded','changed','unknown'].includes(f.change)?'warn':f.change==='narrowed'?'accent':'dim';
    const b=button('line',false,()=>{
      field=f.key;inspect(f.key);
      if(window.matchMedia('(max-width:960px)').matches)$('detail').scrollIntoView({block:'nearest'});
    },node('span',f.label),node('span',f.need),node('span',changes[f.change],change),
      node('span',fmt(f.state),'tag '+shade(f.state)),node('span',value,value==='—'?'dim':''));
    b.dataset.key=f.key;
    b.setAttribute('aria-label',[f.label,f.need,changes[f.change],fmt(f.state),'整包预览 '+value].join('，'));
    $('matrix').append(b);
  });
  $('summary').textContent='¹ 比较商家当前需求与用户已授权的条件范围。'+(s.rules.length?'当前触发的规则　'+s.rules.join(' · '):'当前未触发附加规则。');
  showChanges(s,selected.steps[j-1]);
  inspect(field&&s.fields.some(f=>f.key===field)?field:focusField(s));
}
function inspect(k){
  const s=selected.steps[step],f=s.fields.find(item=>item.key===k);
  for(const b of $('matrix').querySelectorAll('button'))b.setAttribute('aria-pressed',String(b.dataset.key===k));
  const title=wrap('row spread detailtitle',node('h2',f.label),node('span',fmt(f.state),'tag '+shade(f.state)));
  const dl=node('dl');
  function pair(label,val){dl.append(wrap('',node('dt',label),node('dd',val)))}
  pair('字段标识',f.key+' · '+f.tier);pair('商家需求',f.need);
  pair('需求范围',!s.consented?'尚无授权版本':s.consented===s.version?'与已授权版本相同':changes[f.change]+'（'+s.consented+' → '+s.version+'）');
  pair('依据来源',f.source||'—');
  pair('可用值',Object.hasOwn(s.eligible,k)?s.eligible[k]:'—');
  pair('整包预览值',Object.hasOwn(s.packet,k)?s.packet[k]:'—');
  const pending=s.consented?'商家当前的索取范围超出旧授权或尚未核定，需用户同意后再评估。':'需要用户先授权当前用途。';
  const text=f.state==='待授权'?pending:(why[f.state]||'请核对该字段当前状态。');
  const whyNow=text+(f.state==='给'&&s.status!=='ready'?' 整包尚未就绪，该值未进入预览。':'');
  const history=wrap('');history.id='history';
  selected.steps.forEach((x,i)=>{
    const h=x.fields.find(a=>a.key===k);
    if(!h)return;
    const b=button('',i===step,()=>{field=k;go(i)},node('span',stamp(x.at)+'　'+fmt(h.state)));
    b.title=x.event;history.append(b);
  });
  $('detail').replaceChildren(node('div','判定依据','key'),title,dl,node('p',whyNow,'explain'),node('h3','该字段的变化'),history);
}
cases.forEach((c,i)=>$('scenario').add(new Option(c.title,String(i))));
$('scenario').onchange=()=>showScenario(Number($('scenario').value));
$('prev').onclick=()=>go(step-1);$('next').onclick=()=>go(step+1);showScenario(0);
"""


def _validate(data: dict[str, Any]) -> None:
    if not data["cases"]:
        raise ValueError("no cases")
    for case in data["cases"]:
        if not case["steps"]:
            raise ValueError("no steps")
        for s in case["steps"]:
            fields = s["fields"]
            keys = {f["key"] for f in fields}
            usable = {f["key"] for f in fields if f["state"] == "给"}
            if not fields or len(keys) != len(fields) or usable != set(s["eligible"]):
                raise ValueError("inconsistent fields or eligibility")
            if s.get("dispatch_allowed") or s["status"] not in {
                "ready",
                "needs_consent",
                "clarify",
                "blocked",
                "abstain",
            }:
                raise ValueError("invalid shadow decision")
            if s["status"] != "ready" and s["packet"]:
                raise ValueError("non-ready packet")
            if s["status"] == "ready" and any(
                f["need"] == "必须" and f["key"] not in s["packet"] for f in fields
            ):
                raise ValueError("required fields missing")
            for k, val in s["packet"].items():
                if k not in usable or val != s["eligible"][k]:
                    raise ValueError("ineligible value in preview")


def export(data: dict[str, Any], target: Path) -> None:
    """Embed only displayed fields and synthetic previews. Exclude hidden facts."""
    _validate(data)
    cases = []
    for c in data["cases"]:
        steps = []
        for s in c["steps"]:
            step = {
                key: s[key]
                for key in (
                    "at",
                    "event",
                    "version",
                    "consented",
                    "status",
                    "trigger",
                    "eligible",
                    "packet",
                    "rules",
                )
            }
            step["fields"] = [
                {
                    key: f[key]
                    for key in (
                        "key",
                        "label",
                        "tier",
                        "need",
                        "state",
                        "change",
                        "source",
                    )
                }
                for f in s["fields"]
            ]
            steps.append(step)
        cases.append({"title": c["title"], "summary": c["summary"], "steps": steps})
    payload = json.dumps(
        cases, ensure_ascii=False, allow_nan=False, separators=(",", ":")
    ).replace("<", r"\u003c")
    fingerprint = base64.b64encode(hashlib.sha256(SCRIPT.encode()).digest()).decode()
    page = PAGE.replace("__HASH__", fingerprint).replace("__JS__", SCRIPT)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(page.replace("__DATA__", payload), encoding="utf-8")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    export(json.loads(args.data.read_bytes()), args.out)
