// 五栏共享结论区，完整证据仍由本版审查记录提供。
const $=id=>document.getElementById(id)
const create=(tag,value,cls)=>{
  const el=document.createElement(tag)
  if(value!=null)el.textContent=value
  if(cls)el.className=cls
  return el
}
function button(name,fn,cls){
  const b=create("button",name,cls)
  b.type="button"
  b.onclick=fn
  return b
}
const press=(b,on)=>{if(b)b.setAttribute("aria-pressed",String(on))}
const accordion=(container,selector)=>{
  if(!container||!container.querySelectorAll)return
  const items=[...container.querySelectorAll(selector)]
  items.forEach(det=>{
    const onToggle=()=>{if(det.open)items.forEach(o=>{if(o!==det)o.open=false})}
    if(det.addEventListener)det.addEventListener("toggle",onToggle)
    else det.ontoggle=onToggle
  })
}

const view=DATA.reader, modules=new Map(DATA.modules.map(m=>[m.id,m]))
const version=DATA.auditVersion?.version||"工作视图", base=DATA.auditVersion?.baseline||null
const createdAt=(DATA.auditVersion?.createdAt||"").replace("T"," ").slice(0,16)
const project=DATA.meta?.project||"项目"
const isInitial=!base
const vLabel=/^audit-v\d+$/.test(version)?"V"+parseInt(version.split("-v")[1],10):version
const bLabel=base&&/^audit-v\d+$/.test(base)?"V"+parseInt(base.split("-v")[1],10):base

let openExpert
document.documentElement.lang="zh-CN"
document.title=project+" · 架构审查 · "+version
if($("title"))$("title").textContent=project+" · 架构审查"

const fit=view.fit
const runtime=view.performance
const runtimeCheck="沿同一用户入口复跑原工作负载，复核整体等待、相关操作回退和未解释差额。"
function runtimePlan(q){
  if(!runtime)return []
  const otherRows=new Set(runtime.rows.filter(row=>!row.issues.includes(q.key)).map(row=>row.line))
  if(!runtime.issues.includes(q.key)&&otherRows.size===runtime.rows.length)return []
  return [...runtime.lines.filter(line=>!otherRows.has(line)),"复测　"+runtimeCheck]
}
const baseFitExtent=view.baselineFitExtent||null
const archShift=(baseFitExtent&&fit?.extent&&baseFitExtent!==fit.extent)?{from:baseFitExtent,to:fit.extent}:null
const proposed=fit?.basis==="inspected"&&["局部调整","逐步迁移"].includes(fit.extent)

// 识别本版真实改动模块（把「仅复评 0 分」与实际改代码/涨分/发现变动拆开）
const rawChanges=Array.isArray(view.changes)?view.changes:[]
const primaryChanges=[]
const reverifyChanges=[]
const changedById=new Map()
const modIdByName=new Map(DATA.modules.map(m=>[m.label||m.id,m.id]))
for(const r of rawChanges){
  const mid=r.id||modIdByName.get(r.name)||null
  const {diff}=r
  const isPrimary=Boolean(
    r.contentChanged||r.scoreChanged||r.findingsChanged||
    (diff!=null&&diff!==0)||
    ["内容修改","新增","移除","模块定义变化"].includes(r.kind)
  )
  const item={...r,id:mid}
  if(isPrimary){
    primaryChanges.push(item)
    if(mid)changedById.set(mid,item)
  }else{
    reverifyChanges.push(item)
  }
}
primaryChanges.sort((a,b)=>((b.diff||0)!==0?1:0)-((a.diff||0)!==0?1:0)||Math.abs(b.diff||0)-Math.abs(a.diff||0))
const sourceChanges=primaryChanges.filter(r=>r.kind==="内容修改").length

// 5 步单焦导航状态
const STEP_DEFS=[
  {id:"changes",panelId:"stepChanges",label:"总览"},
  {id:"arch",panelId:"stepArch",label:"核心架构"},
  {id:"fit",panelId:"fitView",label:"推荐架构"},
  {id:"issues",panelId:"problems",label:"重要问题"},
  {id:"plan",panelId:"decision",label:"解决方案"},
]
let currentStep="changes"

function goStep(stepId,keepScroll=false,notify=true){
  if(!STEP_DEFS.some(step=>step.id===stepId))return
  currentStep=stepId
  const idx=STEP_DEFS.findIndex(s=>s.id===stepId)
  STEP_DEFS.forEach(s=>{
    const p=$(s.panelId)
    if(p)p.hidden=s.id!==stepId
  })
  if($("stepNav")&&$("stepNav").querySelectorAll){
    $("stepNav").querySelectorAll(".step-tab").forEach(btn=>{
      btn.setAttribute("aria-selected",String(btn.dataset.step===stepId))
    })
  }
  const prevBtn=$("stepPrev"), nextBtn=$("stepNext")
  if(prevBtn){
    prevBtn.disabled=idx<=0
     prevBtn.hidden=idx<=0
     prevBtn.textContent=idx>0?"← "+STEP_DEFS[idx-1].label:""
  }
  if(nextBtn){
    nextBtn.disabled=idx>=STEP_DEFS.length-1
     nextBtn.hidden=idx>=STEP_DEFS.length-1
     nextBtn.textContent=idx<STEP_DEFS.length-1?STEP_DEFS[idx+1].label+" →":""
  }
  showFocus()
  if(notify&&parent!==window)parent.postMessage({readerStep:stepId},"*")
  if(!keepScroll&&window.scrollTo)window.scrollTo(0,0)
}

if($("stepNav")&&$("stepNav").querySelectorAll){
  $("stepNav").querySelectorAll(".step-tab").forEach(btn=>{
    btn.onclick=()=>goStep(btn.dataset.step)
  })
}
if($("stepPrev"))$("stepPrev").onclick=()=>{
  const i=STEP_DEFS.findIndex(s=>s.id===currentStep)
  if(i>0)goStep(STEP_DEFS[i-1].id)
}
if($("stepNext"))$("stepNext").onclick=()=>{
  const i=STEP_DEFS.findIndex(s=>s.id===currentStep)
  if(i<STEP_DEFS.length-1)goStep(STEP_DEFS[i+1].id)
}
if($("backToArch"))$("backToArch").onclick=e=>{
  if(e?.preventDefault)e.preventDefault()
  goStep("arch")
}

// 专业模式切换（保留原契约）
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

// 第 3 步：二、推荐架构（默认缩略）
function showFit(){
  const initial=fit?.basis==="requirements"
  $("currentType").textContent=fit?.current||""
  if(!fit){
    $("fitAction").textContent="先核实主链路和问题证据，再评估是否调整架构。"
    return
  }
  for(const [label,value] of [["当前",fit.current||"待核实"],
                            [initial?"需求初判":"推荐",fit.title+" · "+fit.extent]]){
    const card=create("div")
    card.append(create("strong",label),create("p",value))
    $("fitCompare").append(card)
  }
  const fact=$("facts")
  if(fit.current&&fact){
    fact.hidden=false
    const body=create("div",null,"fold-inner")
    for(const [k,t] of Object.entries({entry:"入口",calls:"业务调用",data:"数据",deployment:"部署"}))
      body.append(create("p",t+"　"+fit.evidence[k]))
    for(const flow of view.flows)body.append(create("p",flow.name+"　"+flow.evidence))
    fact.append(body)
  }
  $("fitAction").textContent=fit.action
  if(archShift)$("fitAction").append(`（推荐范围较 ${bLabel} 由「${archShift.from}」变为「${archShift.to}」）`)
  const graph=$("future")
  graph.hidden=!fit.graphs.length
  for(const flow of fit.graphs){
    const existing=view.flows.find(item=>item.name===flow.name)
    if(existing&&proposed){
      graph.append(create("strong",flow.name+" · 当前节点"),
        create("p",existing.nodes.map(node=>node.name).join(" → "),"current-route"))
    }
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
  const whyBody=create("div",null,"fold-inner")
  for(const [k,label] of Object.entries({reason:"理由与效果",cost:"代价",confidence:"判断依据与限制",acceptance:"验收"}))
    whyBody.append(create("p",label+"　"+fit[k]))
  for(const a of fit.axes)
    whyBody.append(create("p",a.label+" · "+({yes:"是",no:"否",unknown:"未知"})[a.value]+"　"+a.evidence))
  for(const q of fit.questions||[])whyBody.append(create("p","需要确认　"+q))
  why.append(whyBody)
  if(fit.scenarios?.length){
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
  accordion($("fitView"),"details.fold-card")
}
showFit()
$("summary").textContent=project+" · "+(view.summary||view.warning||"已登记全工程模块清单、评分与风险分布。")

// 第 2 步：一、核心架构（只纳管核心架构相关模块，默认缩略不铺屏）
const coreModIds=new Set()
for(const f of view.flows||[])for(const n of f.nodes||[])for(const id of n.modules||[])if(modules.has(id))coreModIds.add(id)
const coreModList=[...coreModIds]
const hasFlows=(view.flows||[]).length>0
if($("archScopeNote")){
  $("archScopeNote").textContent=hasFlows
    ?`仅含核心架构相关的 ${coreModList.length} 个模块（全仓 ${DATA.modules.length} 个）· 默认缩略`
    :`首次基线（核心主干模块默认缩略，按需点开）`
}

function showModules(name,ids,spotlightId=null){
  const rows=new Map()
  const selected=[...new Set(ids)].map(id=>modules.get(id)).filter(Boolean)
  const visible=new Set(selected)
  for(const m of selected)for(const id of (m.detach?.peers||[]))if(modules.has(id))visible.add(modules.get(id))
  const ordered=[...visible].sort((a,b)=>(changedById.has(b.id)?1:0)-(changedById.has(a.id)?1:0))
  $("panel").hidden=false
  if($("archCollapsedHint"))$("archCollapsedHint").hidden=true
  $("pt").textContent=name+" · 相关核心模块（"+ordered.length+"）"
  $("grades").replaceChildren()
  for(const m of ordered){
    const ch=changedById.get(m.id)
    const row=create("details",null,"grade"+(ch?" changed-mod":"")), summary=create("summary"), group=create("div")
    rows.set(m.id,row)
    const slot=create("small",null,"slot")
    slot.dataset.type=({joint:2,independent:0})[m.detach?.status]??3
    slot.append(create("b",m.detach?.label||"待验证"))
    group.append(create("div",m.label||m.id,"modName"))
    if(ch){
      const dTxt=ch.diff>0?`+${ch.diff}分`:(ch.diff<0?`${ch.diff}分`:(archShift?"架构收敛":"稳分"))
      group.append(create("span",`本版改动 ${ch.before??"—"}→${ch.after??"—"} (${dTxt})`,"mod-tag-changed"))
    }
    group.append(slot)
    if(m.freshness&&m.score!=null)group.append(create("small","原分 · "+m.freshness))
    const bar=create("span"), ink=create("i")
    row.style.setProperty("--ink",m.freshness?"#596c74":m.score<60?"#b5512a":m.score>=90?"#11785f":"#31689a")
    ink.style.width=(m.score??0)+"%"
    bar.append(ink)
    summary.append(group,bar,create("strong",m.score==null?"未评分":m.score+" 分"),create("em",m.grade||"—"))
    const detail=create("div","关联模块","relNames")
    detail.append(create((m.detach?.peers||[]).length?"mark":"span",m.detach?.association||"无"))
    row.append(summary,detail)
    summary.onclick=event=>{
      event.preventDefault()
      row.open=!row.open
      if(row.open)for(const other of rows.values())if(other!==row)other.open=false
      const active=[...rows].find(([,el])=>el.open)
      const peers=new Set(active?(modules.get(active[0]).detach?.peers||[]):[])
      for(const [id,el] of rows)el.classList.toggle("linked",peers.has(id))
      if(row.open){
        const rects=[row,...Array.from(peers,id=>rows.get(id)).filter(Boolean)].map(e=>e.getBoundingClientRect())
        const top=Math.min(...rects.map(r=>r.top)), bottom=Math.max(...rects.map(r=>r.bottom))
        if(bottom-top<innerHeight-32)window.scrollBy(0,top<16?top-16:Math.max(0,bottom-innerHeight+16))
        else row.scrollIntoView({block:"nearest"})
      }
    }
    if(spotlightId&&m.id===spotlightId)row.open=true
    $("grades").append(row)
  }
  if(spotlightId&&rows.has(spotlightId)){
    const el=rows.get(spotlightId)
    if(el.scrollIntoView)el.scrollIntoView({block:"center"})
  }
}

function collapseArchPanel(){
  $("panel").hidden=true
  $("grades").replaceChildren()
  if($("archCollapsedHint"))$("archCollapsedHint").hidden=false
}

const tabs=$("tabs").querySelector("div"), tree=[], nodeRecords=[]
function branch(parent,n){
  const key=JSON.stringify([n.action,n.name,n.role,n.modules])
  let item=parent.find(x=>x.key===key)
  if(!item){item={...n,key,children:[]};parent.push(item)}
  return item
}
function drawNode(n){
  const el=create("div",null,"branch")
  if(n.action)el.append(create("span",n.action,"arrow"))
  const nodeHasChange=(n.modules||[]).some(id=>changedById.has(id))
  const b=button(n.name,()=>activate(b,n.name,n.modules,n.role),"feature"+(nodeHasChange?" has-change":""))
  if(nodeHasChange)b.append(create("span","有改","node-chg-tag"))
  b.append(create("small",n.role+" · "+(n.modules||[]).length+" 个核心模块"))
  n.control=b
  nodeRecords.push({btn:b,name:n.name,role:n.role,modules:n.modules||[]})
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
function activate(b,name,ids,note,path=[],spotlightId=null){
  for(const other of document.querySelectorAll("#tabs button,#map button"))press(other,other===b||path.includes(other))
  $("help").textContent=note||""
  if(ids&&ids.length)showModules(name,ids,spotlightId)
  else collapseArchPanel()
}

// 默认缩略按钮：「核心全图」仅显示核心流程图、不摊开模块列表；点「展开核心模块」或流程节点才展开
const all=button("核心全图",()=>activate(all,"核心全图",null,""))
tabs.append(all)
for(const f of view.flows||[]){
  let parent=tree
  const path=f.nodes.map(n=>{const entry=branch(parent,n);parent=entry.children;return entry})
  const fMods=path.flatMap(n=>n.modules)
  const fHasChange=fMods.some(id=>changedById.has(id))
  const b=button(f.name+(fHasChange?" · 有改":""),()=>activate(b,f.name,fMods,f.note,path.map(n=>n.control)),fHasChange?"has-change":"")
  tabs.append(b)
}
const priorityInitialMods=[...modules.values()].filter(m=>m.score!=null).sort((a,b)=>{
  const ah=(a.findings||[]).filter(x=>x.sev==="HIGH").length
  const bh=(b.findings||[]).filter(x=>x.sev==="HIGH").length
  return bh-ah||a.score-b.score
}).slice(0,5)
const coreExpandIds=hasFlows?coreModList:priorityInitialMods.map(m=>m.id)
const coreToggleBtn=button(hasFlows?`展开核心模块（${coreModList.length}）↓`:`展开重点模块（${coreExpandIds.length}）↓`,()=>{
  if($("panel").hidden)activate(coreToggleBtn,hasFlows?"核心架构相关模块":"首轮重点关注模块",coreExpandIds,"")
  else activate(all)
})
tabs.append(coreToggleBtn)
$("map").append(...tree.map(drawNode))
if(!tree.length)$("map").append(create("small","本版尚未建立业务主干流程图，当前默认缩略；点上方按钮可展开重点模块，或点右上角「专业模式」看全仓。"))
$("close").onclick=()=>activate(all)
// 初始默认缩略：不展开下方模块列表
activate(all)

function spotlightInArch(mid){
  goStep("arch",true)
  const match=nodeRecords.find(r=>r.modules.includes(mid))
  if(match){
    activate(match.btn,match.name,match.modules,match.role,[],mid)
  }else if(modules.has(mid)){
    const m=modules.get(mid)
    activate(null,m.label||mid,[mid],"",[],mid)
  }
}

// 第 1 步：本版改动（迭代版） / 首次审查基线（V1），全部默认缩略
function showDelta(){
  if($("previous")){
    $("previous").hidden=!base||parent===window
    $("previous").textContent="← 查看上一版基线（"+(bLabel||base)+"）"
    $("previous").onclick=()=>parent.postMessage({baseline:base},"*")
  }
  const listWrap=$("changePrimaryList"), revWrap=$("changeReverify")
  if(isInitial){
    const scored=[...modules.values()].filter(m=>m.score!=null)
    const bEx=scored.filter(m=>m.score>=85).length
    const bGd=scored.filter(m=>m.score>=75&&m.score<85).length
    const bFr=scored.filter(m=>m.score>=65&&m.score<75).length
    const bWn=scored.filter(m=>m.score<65).length
    const d1=create("details",null,"fold-card accent"), s1=create("summary")
    const l1=create("div")
    l1.append(create("div","首次基线 · 健康度分布","fold-kicker"),create("div",`评分分布 · 已评分 ${scored.length} 个模块`,"fold-name"))
    const r1=create("div",null,"fold-right"); r1.append(create("span","","fold-cue"))
    s1.append(l1,r1)
    const in1=create("div",null,"fold-inner")
    const total=Math.max(1,scored.length), bar=create("div",null,"dist-bar")
    for(const [cls,cnt] of [["ex",bEx],["gd",bGd],["fr",bFr],["wn",bWn]]){
      const seg=create("div",null,"dist-seg "+cls); seg.style.width=((cnt/total)*100).toFixed(1)+"%"; bar.append(seg)
    }
    const leg=create("div",null,"dist-legend")
    leg.append(create("span",`85+ 优秀：${bEx} 个`),create("span",`75–84 良好：${bGd} 个`),create("span",`65–74 一般：${bFr} 个`),create("span",`65 以下重点关注：${bWn} 个`))
    in1.append(bar,leg)
    d1.append(s1,in1)
    listWrap.append(d1)

    // 卡片 2（默认缩略）：首轮重点留意模块
    const top3=priorityInitialMods.slice(0,3)
    if(top3.length){
      const d2=create("details",null,"fold-card"), s2=create("summary")
      const l2=create("div")
      l2.append(create("div","优先留意","fold-kicker"),create("div",`首轮最需先关注的 ${top3.length} 个模块（点击展开定位）`,"fold-name"))
      const r2=create("div",null,"fold-right"); r2.append(create("span","","fold-cue"))
      s2.append(l2,r2)
      const in2=create("div",null,"fold-inner"), plist=create("div",null,"prio-list")
      top3.forEach((m,i)=>{
        const pr=create("div",null,"prio-row")
        const hCnt=(m.findings||[]).filter(f=>f.sev==="HIGH").length
        const mCnt=(m.findings||[]).filter(f=>f.sev==="MED").length
        pr.append(create("span",`${i+1}. ${m.label||m.id}（${m.score} 分 ${m.grade||""} · 高 ${hCnt} / 中 ${mCnt}）`))
        pr.append(button("去核心架构定位 →",()=>spotlightInArch(m.id),"btn-outline"))
        plist.append(pr)
      })
      in2.append(plist)
      d2.append(s2,in2)
      listWrap.append(d2)
    }
    accordion(listWrap,"details.fold-card")
    return
  }

  // 迭代版本：顶部一句话结论横幅
  if(!primaryChanges.length){
    listWrap.append(create("div","本版无可展示的模块变化记录。","card-shell"))
  }else{
    primaryChanges.forEach(r=>{
      const det=create("details",null,"fold-card accent"), sum=create("summary")
      const left=create("div")
      left.append(create("div",`${r.kind}`,"fold-kicker"),create("div",r.name,"fold-name"))
      const right=create("div",null,"fold-right")
      right.append(create("span",`${r.before??"—"} → ${r.after??"—"} 分`,"score-pair"))
      let dCls="steady", dTxt=r.diff===0?"评分持平":"评分不可比"
      if(r.diff>0){dCls="up";dTxt="+"+r.diff+" 分"}
      else if(r.diff<0){dCls="down";dTxt=r.diff+" 分"}
      right.append(create("span",dTxt,"score-delta "+dCls),create("span","","fold-cue"))
      sum.append(left,right)

      const grid=create("div",null,"story-grid")
      const b1=create("div",null,"story-block before")
      b1.append(create("div","① 改前什么问题","story-label"),create("p",r.why||"本版未填写改前原因","story-text"))
      const b2=create("div",null,"story-block action")
      b2.append(create("div","② 这版改了什么","story-label"),create("p",r.what||"本版未填写具体改动","story-text"))
      const b3=create("div",null,"story-block after")
      b3.append(create("div","③ 改后什么变化","story-label"),create("p",r.result||"本版未填写复评结果","story-text"))
      grid.append(b1,b2,b3)
      det.append(sum,grid)

      if(r.proof){
        const pf=create("details",null,"proof-fold")
        pf.append(create("summary","展开查看实测门禁与独立复审依据"),create("p",r.proof))
        det.append(pf)
      }
      if(r.id){
        const foot=create("div",null,"card-foot-bar")
        foot.append(button("去「核心架构」里高亮定位此模块 →",()=>spotlightInArch(r.id),"btn-outline"))
        det.append(foot)
      }
      listWrap.append(det)
    })
    accordion(listWrap,"details.fold-card")
  }

  // 顺带复评的未改代码模块默认收到底部
  if(reverifyChanges.length&&revWrap){
    const rf=create("details",null,"reverify-fold")
    rf.append(create("summary",`其余复评记录（${reverifyChanges.length} 个模块）`))
    const rl=create("div",null,"reverify-list")
    reverifyChanges.forEach(r=>{
      rl.append(create("span",`${r.name} · ${r.before??"—"}→${r.after??"—"}分`,"reverify-chip"))
    })
    rf.append(rl)
    revWrap.append(rf)
  }
}
showDelta()

// 第 4 步：三、最重要的三个问题（默认全部缩略）
const selectable=view.issues.filter(q=>q.repair!==false&&!q.gap)
const topIssues=selectable.slice(0,3)
const probTarget=$("problemList")||$("problems")
if($("issueRiskStrip")){
  const h=view.issues.filter(q=>q.severity==="HIGH").length
  const m=view.issues.filter(q=>q.severity==="MED").length
  const l=view.issues.filter(q=>q.severity==="LOW").length
  $("issueRiskStrip").append(
    create("span",`高风险：${h} 项`,"risk-pill "+(h===0?"zero":"high")),
    create("span",`中风险：${m} 项`,"risk-pill"),
    create("span",`低风险：${l} 项`,"risk-pill")
  )
}
if(!topIssues.length)probTarget.append(create("small",view.issues.length||view.warning?"证据或方案不足，暂不排序（可在专业模式查看原始发现）。":"本版没有记录未解决问题。","empty"))
const issueEntries=[]
function occurrenceLines(q){
  const p=q.occurrence
  return p?[p.result,...p.verdict,...p.details]:[]
}
function occurrenceDetails(q){
  const details=create("details")
  details.append(create("summary",q.occurrence?.result||"发生概率待取证"),
    ...occurrenceLines(q).slice(1).map(line=>create("p",line)))
  return details
}
topIssues.forEach((q,i)=>{
  const el=create("article",null,"issue"), body=create("div",null,"specific")
  if(!i)el.id="lead"
  const cue=create("span","查看问题 ▾","cue")
  const ev=create("details")
  ev.append(create("summary","查看依据"),create("p",q.plan.proof),create("pre",q.evidence))
  const b=button("",()=>{
    const opening=body.hidden
    issueEntries.forEach(item=>{
      item.body.hidden=true
      item.btn.setAttribute("aria-expanded","false")
      item.cue.textContent="查看问题 ▾"
      item.ev.open=false
    })
    if(opening){
      body.hidden=false
      b.setAttribute("aria-expanded","true")
      cue.textContent="收起 ▴"
    }
  },"reveal")
  const issueLabel=create("span",q.problem||q.name,"summaryName")
  issueLabel.append(create("small",q.name+" · "+({HIGH:"高风险",MED:"中风险",LOW:"低风险"})[q.severity]))
  b.append(create("span",i+1,"num"),issueLabel,cue)
  b.setAttribute("aria-expanded","false")
  body.hidden=true
  issueEntries.push({btn:b,body,cue,ev})
  const link=create("a",i?"看解决方案 →":"先解决这个问题 →","previewlink")
  link.href="#decision"
  link.onclick=e=>{
    if(e?.preventDefault)e.preventDefault()
    pick(true,i,mode,false,true)
    goStep("plan")
  }
  body.append(create("h3",q.problem),create("p",q.plan.impact),ev)
  body.append(occurrenceDetails(q))
  body.append(link)
  el.append(b,body)
  probTarget.append(el)
})
const otherIssues=view.issues.filter(q=>q.occurrence&&!topIssues.includes(q))
if(otherIssues.length){
  const all=create("details")
  all.append(create("summary","其他问题与发生概率（"+otherIssues.length+" 项）"))
  for(const q of otherIssues){
    const item=create("details")
    item.append(create("summary",q.name+" · "+q.problem),create("p",q.evidence),occurrenceDetails(q))
    if(q.gap)item.append(create("p",q.gap))
    all.append(item)
  }
  probTarget.append(all)
}

// 第 5 步：四、解决方案（完整保留原有契约与多选复制逻辑）
const levels={HIGH:"高",MED:"中",LOW:"低"}
const modes=["长期模式","完美模式"]
const queue=["HIGH","MED","LOW"].flatMap(level=>view.issues.filter(q=>q.severity===level&&q.repair!==false))
const sequence="先核对当前版本、证据和授权，保存可恢复基线。按风险从高到低，每次只处理一个根因。先复现，获授权后按最小范围修复，复测原功能及重试、异常和恢复等相关边界；性能项同条件复测并分开记录基线与实际收益，按风险验收，高风险须独立验收。逐项复评、留版并汇报后再继续。缺证或受阻时停止并列明剩余项。复制不代表授权修改。"
const guard="第 1 步　获得明确授权后，先将当前全部代码（含未提交和未跟踪改动）、必要配置和受影响数据实际备份到受保护且不会被改动覆盖的位置。安全记录时间、位置、范围和恢复方法，不在报告暴露密钥或原始数据。用隔离副本试恢复，核对关键记录并跑通原有核心流程。备份缺失、失败、恢复未验证或验证失败立即停止，验证通过才允许逐项改动。"
const undo="验收失败立即停止，保护新增数据，按已验证方法还原受影响部分，再核对数据并复测核心流程。可能覆盖新增数据时先停下说明冲突。"
const preserve="保留现有架构，不拆分模块，不改变模块间接口、数据边界或部署方式。遇到冲突停止并说明。"
let adopt=false, revealed=false
$("guard").textContent=guard
$("undo").textContent=undo
const preface=()=>adopt?guard+"\n"+undo+"\n按推荐架构调整 · "+fit.title+"。仅限选中项，按推荐策略核验恢复凭据后冻结根因。不得扩大范围。":preserve
const ticks=topIssues.map(()=>new Set())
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
let single=false, mode=0, index=0, stage=0, epoch=0
const picked=new Set(topIssues.length?[0]:[])
const selectedIndexes=()=>[...picked].filter(i=>i>=0&&i<topIssues.length).sort((a,b)=>a-b)
function scope(){
  return single?selectedIndexes().map(i=>topIssues[i]):queue.filter(q=>mode||q.severity!=="LOW")
}
function lines(q){
  const p=plan(q)
  const out=[levels[q.severity]+"等级 · "+q.name+" · "+q.key,"对应问题　"+q.problem,"审查依据　"+q.evidence]
  out.push(...occurrenceLines(q))
  out.push(...runtimePlan(q))
  if(p.conflict)return [...out,"停止　"+p.conflict]
  return [...out,"影响　"+q.plan.impact,"复现与依据　"+q.plan.proof,"目标　"+p.target,"场景示意　"+p.scene,
    ...p.stages.map(s=>s.action+"　现状 "+s.before+" → 目标 "+s.after+"　"+s.effect),
    "取舍　"+p.tradeoff,"适用范围　"+p.scope,phase(p)+(p.confirmation?"　"+p.confirmation:""),
    ...p.steps.map(t=>"· "+t),"回退办法　"+p.rollback,"验收清单",...p.checks.map(t=>"□ "+t)]
}
function makeText(){
  const list=scope()
  if(!list.length)return ""
  const range=single?(list.length===1?"自选方案 · 1 项":"自选方案 · 共 "+list.length+" 项"):modes[mode]+" · "+(mode?"全部等级，含低等级":"全部中、高等级")+" · 共 "+list.length+" 项"
  return [preface(),project+" · "+version+" · "+range,view.goal||"项目目标待核",sequence,
    ...list.flatMap(q=>["",...lines(q)]),"","复查所选范围，记录实际改动、原因、验证结果、分数及关联变化，未验证项不得视作完成。"].join("\n")
}
function compare(){
  const p=plan(topIssues[index]), s=p.stages[stage]
  for(const key of ["before","after"]){
    $(key).querySelector(".mini").textContent=key==="before"?"现状示意":"目标示意"
    $(key).querySelector("output").textContent=s[key]
    $(key).querySelector(".caption").textContent=s.action
  }
  $("takeaway").textContent=s.effect
  $("position").textContent=(stage+1)+" / "+p.stages.length
  $("advance").textContent=p.stages[stage+1]?.action||"重新模拟"
}
$("advance").onclick=()=>{stage=(stage+1)%plan(topIssues[index]).stages.length;compare()}
$("reset").onclick=()=>{stage=0;compare()}
function showPlan(){
  const q=topIssues[index], p=plan(q)
  $("intro").textContent=preface()
  $("planOccurrence")?.replaceChildren(...(q.occurrence?[occurrenceDetails(q)]:[]))
  $("planPerformance")?.replaceChildren(...runtimePlan(q).map(line=>create("p",line)))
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
    const box=create("input"), label=create("label")
    box.type="checkbox";box.checked=ticks[index].has(j)
    box.onchange=()=>{box.checked?ticks[index].add(j):ticks[index].delete(j);count()}
    label.append(box,t)
    return label
  }))
  count()
}
function showBatch(list){
  $("batchIntro").textContent=preface()
  $("batchTitle").textContent=(single?"自选方案":modes[mode])+" · "+list.length+" 项"
  $("modeNote").textContent=Object.entries(levels).map(([l,title])=>title+"等级 "+list.filter(q=>q.severity===l).length+" 项").join("　")
  $("batchList").replaceChildren(...list.map((q,i)=>{
    const row=create("details"), title=create("summary")
    title.append(create("span",(i+1)+" · "+levels[q.severity]+"等级","risk-"+(q.severity==="MED"?"mid":q.severity.toLowerCase())),q.name)
    row.append(title,...lines(q).slice(1).map(t=>create("p",t)))
    return row
  }))
  $("sequence").textContent=sequence
}
function pick(one,i=index,chosen=mode,explicit=false,focusOnly=false){
  if(focusOnly){picked.clear();if(i>=0&&i<topIssues.length)picked.add(i)}
  single=one; mode=chosen; revealed=explicit
  const chosenIds=selectedIndexes()
  if(chosenIds.length===1)index=chosenIds[0]
  else if(i>=0&&i<topIssues.length)index=i
  press($("keep"),!adopt);press($("adopt"),adopt)
  $("safe").hidden=!adopt
  $("blocked").hidden=true
  epoch++
  $("copyStatus").textContent="";$("copyText").hidden=true;$("copyText").value=""
  press($("bulk"),!one);press($("singlePick"),one)
  $("batchPick").hidden=one;$("plans").hidden=!one
  $("batchDetails").hidden=$("planBody").hidden=true
  $("decision").querySelectorAll("details").forEach(d=>d.open=false)
  const list=scope(), first=list.length?plan(list[0]):null
  const singleDetail=one&&list.length===1
  $("priority").textContent=!list.length?(one?"请至少勾选 1 个问题以生成方案。":"本范围没有未解决问题。"):first.conflict?"暂停 · "+first.conflict:
    (adopt?"恢复验证通过后，":"")+(singleDetail?"本次只做　":one?"已自选 "+list.length+" 项 · 优先处理　":"优先处理　")+first.target
  for(const [k,id] of ["long","full"].entries()){
    const show=explicit&&!one&&k===mode
    press($(id),k===mode)
    $(id).setAttribute("aria-expanded",String(show))
    $(id+"Count").hidden=!show
    $(id+"Count").textContent=show?(mode?"所有等级，含低等级":"全部中、高等级")+" · 共 "+list.length+" 项":""
  }
  Array.from($("plans").children).forEach((b,k)=>press(b,picked.has(k)))
  $("readMore").disabled=!list.length
  $("readMore").textContent=singleDetail?"展开方案详情 ↓":one&&list.length?"展开所选清单（"+list.length+" 项）↓":"展开修复清单 ↓"
  $("readMore").setAttribute("aria-expanded","false")
  $("readMore").setAttribute("aria-controls",singleDetail?(first.conflict?"blocked":"planBody"):"batchDetails")
  $("copyOne").textContent=one?(list.length?"复制所选方案（"+list.length+" 项）":"复制所选方案"):"复制"+modes[mode]+"方案"
  $("copyOne").disabled=!list.length
  if(singleDetail&&!first.conflict)showPlan()
  else $("batchList").replaceChildren()
  if(currentStep==="plan")showFocus()
}
topIssues.forEach((q,i)=>{
  const b=button("",()=>{
    picked.has(i)?picked.delete(i):picked.add(i)
    pick(true,i)
  })
  b.append(create("span",(i+1)+"　"+q.name))
  if(!i)b.append(create("small","首选"))
  $("plans").append(b)
})
$("singlePick").disabled=!topIssues.length
$("singlePick").onclick=()=>{
  if(!selectedIndexes().length&&topIssues.length)picked.add(0)
  pick(true)
}
$("bulk").onclick=()=>pick(false)
$("long").onclick=()=>pick(false,index,0,true)
$("full").onclick=()=>pick(false,index,1,true)
$("readMore").onclick=()=>{
  const list=scope(), singleDetail=single&&list.length===1
  const conflict=singleDetail&&plan(list[0]).conflict
  const box=conflict?$("blocked"):singleDetail?$("planBody"):$("batchDetails")
  if(conflict)box.textContent=preface()+" 暂停处理　"+conflict
  if(box.hidden&&!singleDetail)showBatch(list)
  box.hidden=!box.hidden
  if(box.hidden)box.querySelectorAll("details").forEach(d=>d.open=false)
  const label=singleDetail?"方案详情":single?"所选清单（"+list.length+" 项）":"修复清单"
  $("readMore").textContent=(box.hidden?"展开":"收起")+label+(box.hidden?" ↓":" ↑")
  $("readMore").setAttribute("aria-expanded",String(!box.hidden))
}
$("copyOne").onclick=async()=>{
  const text=makeText(), stamp=++epoch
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

function showPerformance(){
  const value=$("runtimeValue"), source=$("runtimeSource")
  if(!runtime){
    value.textContent="未测"
    source.textContent="本版没有可展示的端到端计时记录。"
    return
  }
  const {before,after,reductionPct,rows,lines}=runtime
  const ms=run=>run.mean.toFixed(2)+" ms"
  value.textContent=reductionPct==null?(before&&!after&&isInitial?ms(before):runtime.status):
    reductionPct===0?"平均耗时持平":
      `均值${reductionPct<0?"增加":"减少"} ${Math.abs(reductionPct).toFixed(2)}%`
  if(reductionPct!=null){
    const max=Math.max(before.mean,after.mean)
    const timing=$("runtimeTimes")
    for(const [label,run] of [["改前",before],["改后",after]]){
      const row=create("div",null,"timing-row")
      const meter=create("meter")
      meter.min=0
      meter.max=max
      meter.value=run.mean
      meter.setAttribute("aria-label",label+"端到端平均耗时")
      row.append(create("span",label),meter,create("b",ms(run)))
      timing.append(row)
    }
  }
  const runs=[before,after].filter(Boolean)
  const provenance=[...new Set(runs.map(run=>run.source))]
  source.textContent=[lines[0],...provenance].join(" · ")
  $("runtimeHighlights").replaceChildren(...rows.filter(row=>row.deltaMs!==0).map(row=>
    create("p",`${row.operation} · ${row.deltaMs>0?"节省":"回退"} ${Math.abs(row.deltaMs).toFixed(2)} ms`,
      row.deltaMs<0?"setback":"")))
  $("runtimeEvidence").hidden=false
  $("runtimeMetrics").replaceChildren(...lines.slice(1).map(line=>create("p",line)))
}

const riskCount=level=>view.issues.filter(q=>q.severity===level).length
const scored=[...modules.values()].filter(m=>m.score!=null)
const comparableScore=base&&primaryChanges.find(row=>Number.isFinite(row.diff)&&row.diff!==0)
const ledgerDelta=base?DATA.auditDelta:null
function showOverviewMetrics(){
  const metrics=$("overviewMetrics")
  function metric(label,value){
    const row=create("p",label)
    row.append(create("strong",value))
    metrics.append(row)
  }
  if(scored.length)metric(`本版平均评分 · ${scored.length}/${modules.size} 个模块`,
    (scored.reduce((sum,m)=>sum+m.score,0)/scored.length).toFixed(1)+" 分")
  if(comparableScore)metric(comparableScore.name+" · 同口径评分",`${comparableScore.before} → ${comparableScore.after} 分`)
  if(base&&!comparableScore&&primaryChanges.some(row=>row.scoreChanged))metric("评分变化","不可比")
  if(ledgerDelta&&Number.isInteger(ledgerDelta.newIssues)&&Number.isInteger(ledgerDelta.resolvedIssues)){
    metric("对比 "+bLabel+" 的问题变化",`新增 ${ledgerDelta.newIssues} / 移除 ${ledgerDelta.resolvedIssues}`)
  }else if(modules.size||view.issues.length){
    metric("本版风险",`高 ${riskCount("HIGH")} / 中 ${riskCount("MED")} / 低 ${riskCount("LOW")}`)
  }
  metrics.hidden=!metrics.children.length
}

function showFocus(){
  const panel=STEP_DEFS.find(step=>step.id===currentStep)
  const versionLabel=version==="工作视图"?version:`${vLabel} · ${isInitial?"首次审查":DATA.repairReview?.version===version||sourceChanges?"改后复评":"增量复评"}`
  $("focusLabel").textContent=versionLabel+" / "+panel.label
  let title, reason, action, run
  switch(currentStep){
    case "changes": {
      const resolved=ledgerDelta?.resolved?.[0]
      const risk=topIssues.find(issue=>issue.severity==="HIGH")||topIssues[0]
      const removedTitle=(resolved?.text||resolved?.summary||"").split(/[。！？\n]/,1)[0]
      title=removedTitle?`复评清单已移除「${removedTitle}」`:
        base&&sourceChanges?`本版修改 ${sourceChanges} 个模块的源码`:
        isInitial&&risk?risk.problem:
        isInitial?`审查覆盖 ${modules.size} 个模块`:"本版模块与发现概况"
      reason=resolved?(risk?`仍需关注「${risk.problem}」。${risk.plan.impact||""}`:"详见本版问题清单和复评证据。"):
        base?(view.changes==null?"缺少可核对的模块对照。":`与 ${bLabel} 对照，以下列出本版记录的模块变化。`):
        `覆盖 ${modules.size} 个模块，高风险 ${riskCount("HIGH")} 项，中风险 ${riskCount("MED")} 项。`+
          (risk?.plan.impact||view.warning||(createdAt?" 审查时间 "+createdAt:""))
      action=risk?"看重点问题":"看核心架构"
      run=()=>goStep(risk?"issues":"arch")
      break
    }
    case "arch": {
      const changed=primaryChanges.find(row=>coreModIds.has(row.id))
      const flow=view.flows.find(item=>item.nodes.some(node=>node.modules.includes(changed?.id)))||view.flows[0]
      title=flow?flow.name+(changed?" · 关注"+changed.name:""):"本版尚缺核心链路取证"
      reason=flow?.note||flow?.evidence||"可先从本版模块、调用关系及评分中定位主链路。"
      action=changed?"定位关键模块":"看推荐架构"
      run=changed?()=>spotlightInArch(changed.id):()=>goStep("fit")
      break
    }
    case "fit":
      title=fit?fit.title+" · "+fit.extent:"调整范围待定"
      reason=fit?.reason||"当前架构与推荐方案的差异尚待取证。"
      action="看修复方案"
      run=()=>goStep("plan")
      break
    case "issues": {
      const issue=topIssues[0]
      title=issue?.problem||"本版暂无可排序的重点问题"
      reason=issue?[issue.plan.impact,issue.occurrence?.result||"发生概率待取证"].filter(Boolean).join(" · "):
        view.warning||`本版记录 ${view.issues.length} 项发现，详见专业模式。`
      action=issue?"看这项方案":"看解决方案"
      run=()=>{
        if(issue)pick(true,0,mode,false,true)
        goStep("plan")
      }
      break
    }
    case "plan": {
      const first=scope()[0]
      const selected=first&&plan(first)
      title=$("priority").textContent
      reason=selected?.conflict|| (adopt?"先通过隔离恢复门禁，再逐项修改与验收。":
        selected?.checks?.[0]||selected?.tradeoff||"核对本次处理范围与验收依据。")
      action=first?"看步骤与验收":"回看重要问题"
      run=first?()=>{
        if($("readMore").getAttribute("aria-expanded")!=="true")$("readMore").click()
        $("readMore").scrollIntoView({block:"start"})
      }:()=>goStep("issues")
      break
    }
  }
  $("focusTitle").textContent=title
  $("focusReason").textContent=reason
  $("focusAction").textContent=action+" →"
  $("focusAction").onclick=run
}

if(parent!==window){
  window.addEventListener("message",event=>{
    if(event.source===parent&&typeof event.data?.readerStep==="string")
      goStep(event.data.readerStep,false,false)
  })
  parent.postMessage({readerReady:true,readerBaseline:base},"*")
}
showPerformance()
showOverviewMetrics()
goStep("changes",true,false)
