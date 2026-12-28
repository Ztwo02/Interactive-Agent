import {request, workspace as w} from './api.js'
import {node, button, notice, ask, info} from './ui.js'
import {register, role, showSection, field, check, form, row, pane, timestamp, disclosure, reloadSection, uuid} from './project.js'
import {settings} from './policies.js'

const statuses={
  draft:'草稿',pending:'待审批',approved:'已批准，等待执行',checking:'执行前复核',submitting:'提交中',
  observing:'已受理，核验中',verified:'已验证',failed:'执行失败',uncertain:'待核查',stale:'需重新申请',
  withdrawn:'已撤回',rejected:'已拒绝',expired:'已过期'
}
const active=['draft','pending','approved','checking','submitting','observing','uncertain']
const open=args=>showSection('changes',args)
export const openChange=id=>open({id})
export const propose=(run,target)=>open({run,target})
export const changeStatus=name=>statuses[name]||name
export const preview=id=>open({preview:id})
const back=()=>button('全部申请',()=>open({}))
const textOf=p=>p.action==='scale'?p.before+' → '+p.after+' 个副本':'逐批替换 '+p.before+' 个 Pod'
const badge=item=>changeStatus(item.status)+(item.status==='pending'?' · 第 '+item.level+' 级':'')
const showChain=(plan,names)=>plan.stages.map((ids,i)=>'第 '+(i+1)+' 级  '+ids.map(id=>names[id]||'待核对').join(' 或 ')).join('，')
const safe=(fn)=>async e=>{
  const btn=e.currentTarget
  if(btn.disabled) return
  btn.disabled=true
  try { await fn() }
  catch(error) { notice(error.message) }
  finally { btn.disabled=false }
}

function observation(obs) {
  const box=node('div',null,'sample')
  box.append(node('p',obs.resource,'mono'),node('p','采样时间 '+timestamp(obs.sampled_at),'subtle'))
  for(const pod of obs.pods) {
    const exits=pod.recent_exits.map(x=>x.reason+' · '+x.exitCode+(x.finishedAt?' · '+timestamp(x.finishedAt):''))
    box.append(row(pod.name,(pod.ready?'已就绪':'未就绪')+' · 重启 '+pod.restarts+' 次 · '+(exits.join('，')||'未记录上次退出')))
  }
  const state=obs.health===undefined?'':obs.health?' · 服务探测通过':' · 服务探测失败'
  box.append(node('p','可用副本 '+obs.available+' · 就绪端点 '+obs.serving+
        ' · 自动扩缩容'+(obs.autoscaling?'已接管':'未接管')+state,'subtle'))
  for(const e of obs.events||[]) box.append(node('p',timestamp(e.time)+' · '+e.reason,'subtle'))
  return disclosure('查看现场 · '+obs.ready+'/'+obs.replicas+' 就绪',box)
}

function showPreview(view,p,names) {
  const top=pane(p.title)
  top.classList.add('changeSummary')
  top.append(node('p',textOf(p),'changeDiff'),node('p',p.impact,'subtle'))
  const facts=info({'目标':p.resource,'审批方式':p.plan.rule+' · '+p.plan.risk+'风险',
    '审批顺序':showChain(p.plan,names),'资源 UID':p.resource_uid})
  top.append(facts,observation(p.sample))
  view.append(top)
}

function makePreview(view,args,{items:targets,suggestion}) {
  const options=targets.filter(t=>t.writable && t.actions.length && (!args.target||t.id===args.target))
  view.append(row(args.edit?'更新申请参数':'准备变更','先读取最新现场并计算审批链，确认后再建单。',back()))
  if(!options.length) {
    view.append(node('p','没有开放这个目标的变更权限，请联系项目管理员。','warn'))
    return
  }
  const target=field('测试服务','target',options[0].id,{tag:'select',choices:options.map(t=>[t.id,t.id])})
  const hint=!args.edit && suggestion?.target===options[0].id?suggestion:null
  const desired=args.desired??hint?.replicas
  const action=field('动作','action','',{tag:'select',choices:[]})
  const count=field('目标副本数','replicas',desired??'',{type:'number',min:1,max:100})
  const caption=node('p',null,'subtle fullLine')
  const change=()=>{
    count.hidden=action.querySelector('select').value!=='scale'
    count.querySelector('input').disabled=count.hidden
  }
  function choose() {
    const t=options.find(item=>item.id===target.querySelector('select').value)
    const sel=action.querySelector('select')
    sel.replaceChildren(...t.actions.map(name=>new Option(name==='restart'?'滚动重启':'调整副本数',name)))
    if(desired&&t.actions.includes('scale')) sel.value='scale'
    const input=count.querySelector('input')
    input.min=t.minimum
    input.max=t.maximum
    caption.textContent=t.resource+' · 允许 '+t.minimum+' 至 '+t.maximum+' 个副本'
    change()
  }
  target.onchange=choose
  action.onchange=change
  choose()
  view.append(form([target,action,count,caption],'读取现场并预览',async data=>{
    const body={run_id:args.run,target:data.target,action:data.action}
    if(data.action==='scale') body.replicas=Number(data.replicas)
    const p=await request('/changes/previews','POST',body)
    await open({preview:p.id,edit:args.edit,revision:args.revision,follow:args.follow})
  }))
}

async function reviewPreview(view,args) {
  const p=await request('/changes/previews/'+args.preview)
  if(p.request_id) return openChange(p.request_id)
  const people=(await request('/members')).items
  const names=Object.fromEntries(people.map(person=>[person.id,person.name]))
  view.append(row('变更预览','预览有效至 '+timestamp(p.expires_at),back()))
  showPreview(view,p,names)
  const id=uuid()
  if(new Date(p.expires_at).getTime()<=Date.now()) {
    view.append(button('重新采样',()=>open({...args,preview:null,run:p.run_id,target:p.target,desired:p.desired})))
    return
  }
  view.append(form([check('验证成功后，在原对话追加一次复查','follow',args.follow||false)],
    args.edit?'保存为新版本':'创建草稿',async data=>{
      const body={preview_id:p.id,follow:Boolean(data.follow)}
      if(args.edit) body.revision=args.revision
      const item=await request('/changes'+(args.edit?'/'+args.edit:''),args.edit?'PATCH':'POST',body,id)
      await openChange(item.id)
    }))
}

function executionView(item) {
  const ex=item.execution
  const box=pane('执行与核验')
  const details=info({'执行编号':ex.id,'执行实例':ex.worker,
    '记录意图':ex.intent_at?timestamp(ex.intent_at):'尚未发出',
    '集群受理':ex.accepted_at?timestamp(ex.accepted_at):'尚未确认',
    '集群资源版本':ex.receipt?.rv,'复查 Run':ex.follow_up_run_id})
  box.append(details)
  if(ex.observation) box.append(observation(ex.observation))
  if(['observing','uncertain'].includes(item.status)) {
    box.append(button('只读核对现场',safe(async()=>{
      await request('/executions/'+ex.id+'/reconcile','POST')
      notice('已安排重新读取现场，不会重复提交')
    })))
  }
  return box
}

function act(view,item) {
  const p=item.preview
  const path='/changes/'+item.id
  const id=uuid()
  const actions=node('div',null,'actionBar')
  if(item.mine && item.status==='draft') {
    const submit=button('提交审批',()=>ask({
      title:'确认提交审批？',content:node('p',p.title+'，'+textOf(p)+'。审批通过后，执行器会再次核对现场。'),
      submit:'确认提交',action:async()=>{
        await request(path+'/submit','POST',{revision:item.revision},id)
        await reloadSection()
      }
    }))
    submit.className='primary'
    actions.append(submit)
  }
  if(item.mine && ['draft','pending','approved','stale','expired'].includes(item.status)) {
    actions.append(button('重新采样并修改',()=>open({run:p.run_id,target:p.target,desired:p.desired,
      edit:item.id,revision:item.revision,follow:item.follow})))
  }
  if(item.mine && ['failed','withdrawn','rejected','verified'].includes(item.status)) {
    actions.append(button('重新申请',()=>open({run:p.run_id,target:p.target,desired:p.desired})))
  }
  if(item.can_withdraw) actions.append(button('撤回申请',()=>ask({
    title:'撤回这份申请？',content:node('p','只有在执行器领取前才能撤回。'),submit:'确认撤回',
    action:async()=>{
      await request(path+'/withdraw','POST',{revision:item.revision})
      await reloadSection()
    }
  })))
  if(item.can_decide) {
    const vote=decision=>{
      const input=node('textarea')
      input.placeholder='写下核对依据或拒绝的原因'
      input.maxLength=256
      const accept=decision==='approve'
      const final=accept && item.level===p.plan.stages.length
      ask({title:accept?'批准第 '+item.level+' 级？':'拒绝这份申请？',
        content:node('p',p.title+'，'+textOf(p)+'。'+(final?'这是最后一级，通过后将进入执行前复核。':'')),
        field:input,submit:accept?'确认批准':'确认拒绝',
        action:async reason=>{
          await request(path+'/decisions','POST',{decision,reason,level:item.level,revision:item.revision},id)
          await reloadSection()
        }})
    }
    const accept=button('批准',()=>vote('approve'))
    accept.className='primary'
    actions.append(accept,button('拒绝',()=>vote('reject')))
  }
  view.append(actions)
}

function display(view,item) {
  view.append(row(badge(item),item.names[item.applicant]+' · 第 '+item.revision+' 版 · '+timestamp(item.created_at),back()))
  if(item.reason) view.append(node('p',item.reason,'warn'))
  showPreview(view,item.preview,item.names)
  const audit=pane('审批记录',item.follow?'验证通过后，将在申请人的原对话中追加一次复查。':'')
  audit.append(node('p','申请编号 '+item.id,'mono'))
  for(const s of item.steps) audit.append(row('第 '+s.level+' 级 · '+item.names[s.actor]+' · '+
    (s.decision==='approve'?'已批准':'已拒绝'),s.reason+' · '+timestamp(s.at)))
  if(['pending','draft','approved'].includes(item.status)) audit.append(node('p','有效至 '+timestamp(item.expires_at),'subtle'))
  view.append(audit)
  if(!w.readOnly) act(view,item)
  if(item.execution) view.append(executionView(item))
}

function summary(view,items) {
  const groups=[['需要我处理',x=>x.can_decide],['进行中',x=>!x.can_decide&&active.includes(x.status)],
    ['历史申请',x=>!active.includes(x.status)]]
  for(const [name,filter] of groups) {
    const rows=items.filter(filter)
    if(!rows.length) continue
    const part=pane(name)
    for(const x of rows) part.append(row(x.preview.title+' · '+textOf(x.preview),
      badge(x)+' · '+x.names[x.applicant]+' · '+timestamp(x.created_at),button('查看申请',()=>openChange(x.id))))
    view.append(part)
  }
  if(!items.length) view.append(pane('暂无申请','在对话中检查测试服务，核对现场后可从回答里准备变更。'))
}

register('changes','变更审批','approval',async(view,args,isCurrent)=>{
  if(args.preview) return reviewPreview(view,args)
  if(args.run) return makePreview(view,args,await request('/targets?run_id='+encodeURIComponent(args.run)))
  const path='/changes'+(args.id?'/'+args.id:'')
  const data=await request(path)
  if(args.id) display(view,data)
  else {
    summary(view,data.items)
    if(role('admin')&&!w.readOnly) {
      const targets=(await request('/targets')).items
      const people=(await request('/members')).items
      await settings(view,targets,people)
    }
  }
  let polling=false
  const version=rows=>JSON.stringify(rows.map(x=>[x.id,x.status,x.level,x.revision,x.execution?.updated_at]))
  const stamp=data=>version(args.id?[data]:data.items)
  const refresh=setInterval(async()=>{
    if(!isCurrent()||document.hidden||polling) return
    polling=true
    try {
      const fresh=await request(path)
      if(!isCurrent()||stamp(fresh)===stamp(data)) return
      if(!args.id && view.querySelector('details[open]')) {
        if(!view.querySelector('.inboxRefresh')) {
          const b=button('申请列表有变化，点击刷新',reloadSection)
          b.classList.add('inboxRefresh')
          view.querySelector('h2').after(b)
        }
        return
      }
      if(view.querySelector('details[open]') && args.id && data.status===fresh.status) return
      await reloadSection()
    } catch(error) {
      if(isCurrent()&&[403,404].includes(error.status)) {
        clearInterval(refresh)
        view.replaceChildren(node('p','当前无权查看这份申请。','subtle'),back())
      }
    } finally { polling=false }
  },args.id?3200:9000)
  return ()=>clearInterval(refresh)
})
