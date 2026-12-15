const $=id=>document.getElementById(id)
try{
 const key=new URLSearchParams(location.search).get('view')||'fitness.update.1.0'
 const response=await fetch('./results.json')
 if(!response.ok)throw Error()
 const items=await response.json()
 if(!Object.hasOwn(items,key))throw Error()
 const row=items[key]
 $('name').textContent=row.name
 $('text').textContent=row.message
 for(const [label,value] of row.fields){
  const wrap=document.createElement('div'),k=document.createElement('dt'),v=document.createElement('dd')
  k.textContent=label;v.textContent=value;wrap.append(k,v);$('fields').append(wrap)
 }
}catch{$('text').textContent='暂时无法查看这次安排，请重新打开示例。'}
