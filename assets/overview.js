// 模块、发现和版本均来自本次审查，页面状态只在本页保留。
const $=id=>document.getElementById(id)
const create=(tag,value,cls)=>{
  const el=document.createElement(tag)
  if(value!=null)el.textContent=value
  if(cls)el.className=cls
  return el
}
function button(name,fn,cls){
  const b=create("button",name,cls)
  b.onclick=fn
  return b
}
const press=(b,on)=>b.setAttribute("aria-pressed",String(on))
const view=DATA.reader, modules=new Map(DATA.modules.map(m=>[m.id,m]))
const version=DATA.auditVersion.version||"工作视图", base=DATA.auditVersion.baseline
const project=DATA.meta.project||"项目"
let openExpert
document.documentElement.lang="zh-CN"
document.title=project+" · 架构审查 · "+version
$("title").textContent="一、核心架构"
const fit=view.fit
const proposed=fit?.basis==="inspected"&&["局部调整","逐步迁移"].includes(fit.extent)
function showFit(){
  const initial=fit?.basis==="requirements"
  $("currentType").textContent=fit?.current||(initial?"仅有需求，尚未核实当前架构":"当前类型待验证")
  $("fitTitle").textContent=fit?(initial?"仅需求初判 · ":"")+fit.title+" · "+fit.extent:"本版未记录推荐依据，待验证"
  if(!fit)return
  const fact=$("facts")
  if(fit.current){
    fact.hidden=false
    for(const [k,t] of Object.entries({entry:"入口",calls:"业务调用",data:"数据",deployment:"部署"}))
      fact.append(create("p",t+"　"+fit.evidence[k]))
    for(const flow of view.flows)fact.append(create("p",flow.name+"　"+flow.evidence))
  }
  $("fitAction").textContent=fit.action
  const graph=$("future")
  graph.hidden=!fit.graphs.length
  for(const flow of fit.graphs){
    const row=create("div",null,"route")
    for(const [i,n] of flow.nodes.entries()){
      if(i){
        const link=create("i",n.action)
        link.append(create("small",n.edge+"连接"))
        row.append(link)
      }
      const node=create("span")
      node.append(create("b",n.name),create("small",n.role),create(n.change==="保留"?"small":"em",n.change))
      row.append(node)
    }
    graph.append(create("strong",flow.name+" · "+(fit.extent==="保持现状"?"沿用现有流程":"预期，未实施")),row)
  }
  const why=$("whyFit")
  why.hidden=false
  for(const [k,label] of Object.entries({reason:"理由与效果",cost:"代价",confidence:"判断依据与限制",acceptance:"验收"}))
    why.append(create("p",label+"　"+fit[k]))
  for(const a of fit.axes)
    why.append(create("p",a.label+" · "+({yes:"是",no:"否",unknown:"未知"})[a.value]+"　"+a.evidence))
  for(const q of fit.questions||[])why.append(create("p","需要确认　"+q))
  if(!fit.scenarios?.length)return
  $("simulation").hidden=false
  $("simTitle").textContent="试一试 · "+fit.scene+"（示意）"
  const buttons=$("simButtons")
  function choose(item,b){
    for(const el of buttons.children)press(el,b===el)
    $("simBefore").textContent="当前架构 · 示意　"+item.before
    $("simAfter").textContent="推荐架构 · 预期　"+item.after
  }
  for(const item of fit.scenarios){
    const b=button(item.action,()=>choose(item,b))
    buttons.append(b)
  }
  buttons.firstChild.click()
}
showFit()
$("summary").textContent=project+" · "+(view.summary||view.warning)
function switchStyle(expert){
  $("overview").hidden=expert
  $("professional").hidden=!expert
  $("readerStyle").media=expert?"not all":"all"
  $("expertStyle").media=expert?"all":"not all"
  window.scrollTo(0,0)
}
function leaveExpert(){
  switchStyle(false)
  $("professionalButton").focus({preventScroll:true})
}
$("professionalButton").onclick=()=>{
  switchStyle(true)
  openExpert??=startExpert()
  openExpert()
  $("returnSimple").focus({preventScroll:true})
}

function showModules(name,ids){
  const rows=new Map()
  const selected=[...new Set(ids)].map(id=>modules.get(id)).filter(Boolean)
  // 明确要求联动的对方即使在其他功能中，也要能在当前列表看到。
  const visible=new Set(selected)
  for(const m of visible)for(const id of m.detach.peers)visible.add(modules.get(id))
  $("panel").hidden=false
  $("pt").textContent=name+" · 相关模块"
  $("grades").replaceChildren()
  for(const m of visible){
    const row=create("details",null,"grade"),summary=create("summary"),group=create("div")
    rows.set(m.id,row)
    const slot=create("small",null,"slot")
    slot.dataset.type=({joint:2,independent:0})[m.detach.status]??3
    slot.append(create("b",m.detach.label))
    group.append(create("div",m.label||m.id,"modName"),slot)
    if(m.freshness&&m.score!=null)group.append(create("small","原分 · "+m.freshness))
    const bar=create("span"),ink=create("i")
    row.style.setProperty("--ink",m.freshness?"#596c74":m.score<60?"#b5512a":m.score>=90?"#11785f":"#31689a")
    ink.style.width=(m.score??0)+"%"
    bar.append(ink)
    summary.append(group,bar,create("strong",m.score==null?"未评分":m.score+" 分"),create("em",m.grade||"—"))
    const detail=create("div","关联模块","relNames")
    detail.append(create(m.detach.peers.length?"mark":"span",m.detach.association))
    row.append(summary,detail)
    summary.onclick=event=>{
      event.preventDefault()
      row.open=!row.open
      if(row.open)for(const other of rows.values())if(other!==row)other.open=false
      const active=[...rows].find(([,el])=>el.open)
      const peers=new Set(active?modules.get(active[0]).detach.peers:[])
      for(const [id,el] of rows)el.classList.toggle("linked",peers.has(id))
      if(row.open){
        const rects=[row,...Array.from(peers,id=>rows.get(id)).filter(Boolean)].map(e=>e.getBoundingClientRect())
        const top=Math.min(...rects.map(r=>r.top)), bottom=Math.max(...rects.map(r=>r.bottom))
        if(bottom-top<innerHeight-32)window.scrollBy(0,top<16?top-16:Math.max(0,bottom-innerHeight+16))
        else row.scrollIntoView({block:"nearest"})
      }
    }
    $("grades").append(row)
  }
}
const tabs=$("tabs").querySelector("div"), tree=[]
function branch(parent,n){
  const key=JSON.stringify([n.action,n.name,n.role,n.modules])
  let item=parent.find(x=>x.key===key)
  if(!item){item={...n,key,children:[]};parent.push(item)}
  return item
}
function drawNode(n){
  const el=create("div",null,"branch")
  if(n.action)el.append(create("span",n.action,"arrow"))
  const b=button(n.name,()=>activate(b,n.name,n.modules,n.role),"feature")
  b.append(create("small",n.role))
  n.control=b
  const box=create("div",null,"unit")
  box.append(b);el.append(box)
  if(n.children.length){
    const children=create("div",null,"children")
    children.append(...n.children.map(drawNode))
    children.style.setProperty("--depth",Math.max(...n.children.map(c=>c.depth)))
    el.append(children)
  }
  n.depth=1+Math.max(0,...n.children.map(c=>c.depth))
  return el
}
function activate(b,name,ids,note,path=[]){
  for(const other of document.querySelectorAll("#tabs button,#map button"))press(other,other===b||path.includes(other))
  $("help").textContent=note||""
  if(ids)showModules(name,ids)
  else{$("panel").hidden=true;$("grades").replaceChildren()}
}
const all=button("看全图",()=>activate(all,"全部模块",[...modules.keys()],""))
tabs.append(all)
for(const f of view.flows){
  let parent=tree
  const path=f.nodes.map(n=>{const entry=branch(parent,n);parent=entry.children;return entry})
  const b=button(f.name,()=>activate(b,f.name,path.flatMap(n=>n.modules),f.note,path.map(n=>n.control)))
  tabs.append(b)
}
$("map").append(...tree.map(drawNode))
if(!tree.length)$("map").append(create("small","核心流程待验证，可点「看全图」核对已登记模块。"))
$("close").onclick=()=>activate(all)
activate(all)

function showDelta(){
  const rows=view.changes, box=$("changeList")
  $("delta").ontoggle=()=>{if(!$("delta").open)box.querySelectorAll("details").forEach(d=>d.open=false)}
  $("previous").hidden=!base||parent===window
  $("previous").textContent="查看基线 "+base+" ↑"
  $("previous").onclick=()=>parent.postMessage({baseline:base},"*")
  $("deltaTitle").textContent=base?(rows?"本次改动 · "+rows.length+" 个模块":"本次改动 · 基线待核"):
    DATA.auditVersion.version?"首次审查 · 建立评分基线":"工作视图 · 尚未留版"
  $("deltaSub").textContent=base?version+" 对比 "+base:version
  if(!base){
    box.className="base"
    for(const m of modules.values()){
      const span=create("span",m.label||m.id)
      span.append(create("strong",m.score==null?"未评分":m.score+" 分 "+m.freshness),create("small",m.detach.detail))
      box.append(span)
    }
  }else if(!rows?.length)box.textContent=rows?"未记录模块变化。":"缺少可核对的基线，无法比较。"
  else for(const r of rows){
    const d=create("details",null,"change"),s=create("summary"),score=create("div",null,"scoreline")
    score.append(create("em",(r.before??"—")+" → "+(r.after??"—")+" 分"),
      create("strong",r.diff==null?"不可比":(r.diff>0?"+":"")+r.diff+" 分"))
    s.append(create("h3",r.name+" · "+r.kind),score)
    d.append(s)
    for(const [label,text] of [["改了什么",r.what],["为什么改",r.why],["实际结果",r.result],
                             ["验证证据",r.proof],["拆卸变化",r.was===r.now?(r.was==="待验证"?"待验证":"未变 · "+r.now):r.was+" → "+r.now]]){
      const p=create("p")
      p.append(create("span",label),text||"缺少记录，待验证")
      d.append(p)
    }
    box.append(d)
  }
}
showDelta()

const selectable=view.issues.filter(q=>!q.gap)
const topIssues=selectable.slice(0,3)
if(!topIssues.length)$("problems").append(create("small",view.issues.length||view.warning?"证据或方案不足，暂不排序。":"本版没有记录未解决问题。","empty"))
topIssues.forEach((q,i)=>{
  const el=create("article",null,"issue"),body=create("div",null,"specific")
  if(!i)el.id="lead"
  const cue=create("span","查看问题","cue")
  const b=button("",()=>{
    body.hidden=!body.hidden
    b.setAttribute("aria-expanded",String(!body.hidden))
    cue.textContent=body.hidden?"查看问题":"收起"
    if(body.hidden)ev.open=false
  },"reveal")
  b.append(create("span",i+1,"num"),create("span",(i?"":"优先留意 · ")+q.name,"summaryName"),cue)
  b.setAttribute("aria-expanded","false")
  body.hidden=true
  const ev=create("details")
  ev.append(create("summary","查看依据"),create("p",q.plan.proof),create("pre",q.evidence))
  const link=create("a",i?"看解决方案 →":"先解决这个问题 →","previewlink")
  link.href="#decision"
  link.onclick=()=>pick(true,i)
  body.append(create("h3",q.problem),create("p",q.plan.impact),ev,link)
  el.append(b,body)
  $("problems").append(el)
})

const levels={HIGH:"高",MED:"中",LOW:"低"}
const modes=["长期模式","完美模式"]
const queue=["HIGH","MED","LOW"].flatMap(level=>view.issues.filter(q=>q.severity===level))
const sequence="先核对当前版本、证据和授权，保存可恢复基线。按风险从高到低，每次只处理一个根因。先复现，获授权后按最小范围修复，跑原功能及相关回归，按风险验收，高风险须独立验收。逐项复评、留版并汇报后再继续。缺证或受阻时停止并列明剩余项。复制不代表授权修改。"
const guard="第 1 步　获得明确授权后，先将当前全部代码（含未提交和未跟踪改动）、必要配置和受影响数据实际备份到受保护且不会被改动覆盖的位置。安全记录时间、位置、范围和恢复方法，不在报告暴露密钥或原始数据。用隔离副本试恢复，核对关键记录并跑通原有核心流程。备份缺失、失败、恢复未验证或验证失败立即停止，验证通过才允许逐项改动。"
const undo="验收失败立即停止，保护新增数据，按已验证方法还原受影响部分，再核对数据并复测核心流程。可能覆盖新增数据时先停下说明冲突。"
const preserve="保留现有架构，不拆分模块，不改变模块间接口、数据边界或部署方式。遇到冲突停止并说明。"
let adopt=false,revealed=false
$("guard").textContent=guard
$("undo").textContent=undo
const preface=()=>adopt?guard+"\n"+undo+"\n按推荐架构调整 · "+fit.title+"。仅限选中项，按推荐策略核验恢复凭据后冻结根因。不得扩大范围。":preserve
const ticks=selectable.map(()=>new Set())
function plan(q){
  if(q.gap)return {conflict:q.gap}
  if(adopt||fit&&q.plan.keep==="same")return q.plan
  return fit&&q.plan.keep||{conflict:"本版未核实保留架构的可行方案，请先复评。"}
}
function strategy(next){
  if(next&&!proposed)return
  if(adopt!==next)ticks.forEach(t=>t.clear())
  adopt=next
  pick(single,index,mode,revealed)
}
$("keep").onclick=()=>strategy(false)
$("adopt").onclick=()=>strategy(true)
$("adopt").disabled=!proposed
const phase=p=>p.confirmation?"目标已确认 · 实施计划":"实施计划草案"
let single=false,mode=0,index=0,stage=0,epoch=0
function scope(){
  return single?selectable.slice(index,index+1):queue.filter(q=>mode||q.severity!=="LOW")
}
function lines(q){
  const p=plan(q)
  const lines=[levels[q.severity]+"等级 · "+q.name+" · "+q.key,"对应问题　"+q.problem,"审查依据　"+q.evidence]
  if(p.conflict)return [...lines,"停止　"+p.conflict]
  return [...lines,"影响　"+q.plan.impact,"复现与依据　"+q.plan.proof,"目标　"+p.target,"场景示意　"+p.scene,
    ...p.stages.map(s=>s.action+"　现状 "+s.before+" → 目标 "+s.after+"　"+s.effect),
    "取舍　"+p.tradeoff,"适用范围　"+p.scope,phase(p)+(p.confirmation?"　"+p.confirmation:""),
    ...p.steps.map(t=>"· "+t),"回退办法　"+p.rollback,"验收清单",...p.checks.map(t=>"□ "+t)]
}
function makeText(){
  const list=scope()
  if(!list.length)return ""
  const range=single?"单项方案":modes[mode]+" · "+(mode?"全部等级，含低等级":"全部中、高等级")+" · 共 "+list.length+" 项"
  return [preface(),project+" · "+version+" · "+range,view.goal||"项目目标待核",sequence,
    ...list.flatMap((q,i)=>["",...lines(q)]),"","复查所选范围，记录实际改动、原因、验证结果、分数及关联变化，未验证项不得视作完成。"].join("\n")
}
function compare(){
  const p=plan(selectable[index]),s=p.stages[stage]
  for(const key of ["before","after"]){
    $(key).querySelector(".mini").textContent=key==="before"?"现状示意":"目标示意"
    $(key).querySelector("output").textContent=s[key]
    $(key).querySelector(".caption").textContent=s.action
  }
  $("takeaway").textContent=s.effect
  $("position").textContent=(stage+1)+" / "+p.stages.length
  $("advance").textContent=p.stages[stage+1]?.action||"重新模拟"
}
$("advance").onclick=()=>{stage=(stage+1)%plan(selectable[index]).stages.length;compare()}
$("reset").onclick=()=>{stage=0;compare()}
function showPlan(){
  const p=plan(selectable[index])
  $("intro").textContent=preface()
  stage=0
  compare()
  $("planTitle").textContent=p.target
  $("phase").textContent=phase(p)
  $("stepCount").textContent=p.steps.length+" 步"
  $("scene").textContent=p.scene
  $("cost").textContent=p.tradeoff
  $("scope").textContent=p.scope
  $("rollback").textContent=p.rollback
  $("steps").replaceChildren(...p.steps.map(t=>{
    const li=create("li")
    li.append(create("span",t))
    return li
  }))
  const count=()=>$("progress").textContent="手动核对 "+ticks[index].size+" / "+p.checks.length
  $("criteria").replaceChildren(...p.checks.map((t,j)=>{
    const box=create("input"),label=create("label")
    box.type="checkbox";box.checked=ticks[index].has(j)
    box.onchange=()=>{box.checked?ticks[index].add(j):ticks[index].delete(j);count()}
    label.append(box,t)
    return label
  }))
  count()
}
function showBatch(list){
  $("batchIntro").textContent=preface()
  $("batchTitle").textContent=modes[mode]+" · "+list.length+" 项"
  $("modeNote").textContent=Object.entries(levels).map(([l,title])=>title+"等级 "+list.filter(q=>q.severity===l).length+" 项").join("　")
  $("batchList").replaceChildren(...list.map((q,i)=>{
    const row=create("details"),title=create("summary")
    title.append(create("span",(i+1)+" · "+levels[q.severity]+"等级","risk-"+(q.severity==="MED"?"mid":q.severity.toLowerCase())),q.name)
    row.append(title,...lines(q).slice(1).map(t=>create("p",t)))
    return row
  }))
  $("sequence").textContent=sequence
}
function pick(one,i=index,chosen=mode,explicit=false){
  single=one; index=i; mode=chosen; revealed=explicit
  press($("keep"),!adopt);press($("adopt"),adopt)
  $("safe").hidden=!adopt
  $("blocked").hidden=true
  epoch++
  $("copyStatus").textContent="";$("copyText").hidden=true;$("copyText").value=""
  press($("bulk"),!one);press($("singlePick"),one)
  $("batchPick").hidden=one;$("plans").hidden=!one
  $("batchDetails").hidden=$("planBody").hidden=true
  $("decision").querySelectorAll("details").forEach(d=>d.open=false)
  const list=scope(),first=list.length?plan(list[0]):null
  $("priority").textContent=!first?"本范围没有未解决问题。":first.conflict?"暂停 · "+first.conflict:
    (adopt?"恢复验证通过后，":"")+(one?"本次只做　":"优先处理　")+first.target
  for(const [k,id] of ["long","full"].entries()){
    const show=explicit&&!one&&k===mode
    press($(id),k===mode)
    $(id).setAttribute("aria-expanded",String(show))
    $(id+"Count").hidden=!show
    $(id+"Count").textContent=show?(mode?"所有等级，含低等级":"全部中、高等级")+" · 共 "+list.length+" 项":""
  }
  Array.from($("plans").children).forEach((b,k)=>press(b,k===index))
  $("readMore").disabled=!list.length
  $("readMore").textContent=one?"展开方案详情 ↓":"展开修复清单 ↓"
  $("readMore").setAttribute("aria-expanded","false")
  $("readMore").setAttribute("aria-controls",one?(first.conflict?"blocked":"planBody"):"batchDetails")
  $("copyOne").textContent=one?"复制所选方案":"复制"+modes[mode]+"方案"
  $("copyOne").disabled=!list.length
  if(one&&!first.conflict)showPlan()
  else $("batchList").replaceChildren()
}
selectable.forEach((q,i)=>{
  const b=button("",()=>pick(true,i))
  b.append(create("span",(i+1)+"　"+q.name))
  if(!i)b.append(create("small","首选"))
  $("plans").append(b)
})
$("singlePick").disabled=!topIssues.length
$("singlePick").onclick=()=>pick(true)
$("bulk").onclick=()=>pick(false)
$("long").onclick=()=>pick(false,index,0,true)
$("full").onclick=()=>pick(false,index,1,true)
$("readMore").onclick=()=>{
  const conflict=single&&plan(selectable[index]).conflict
  const box=conflict?$("blocked"):single?$("planBody"):$("batchDetails")
  if(conflict)box.textContent=preface()+" 暂停处理　"+conflict
  if(box.hidden&&!single)showBatch(scope())
  box.hidden=!box.hidden
  if(box.hidden)box.querySelectorAll("details").forEach(d=>d.open=false)
  $("readMore").textContent=(box.hidden?"展开":"收起")+(single?"方案详情":"修复清单")+(box.hidden?" ↓":" ↑")
  $("readMore").setAttribute("aria-expanded",String(!box.hidden))
}
$("copyOne").onclick=async()=>{
  const text=makeText(),stamp=++epoch
  if(!text)return
  let copied=false
  try{await navigator.clipboard.writeText(text);copied=true}catch{}
  if(stamp!==epoch)return
  const area=$("copyText")
  if(!copied){
    area.value=text;area.hidden=false;area.focus();area.select()
    try{copied=document.execCommand("copy")}catch{}
  }
  if(copied){area.hidden=true;$("copyOne").focus()}
  $("copyStatus").textContent=copied?"已复制完整方案，未执行备份或修复。":"已选中完整方案，请按 Ctrl+C 或长按复制。"
}
pick(false)
