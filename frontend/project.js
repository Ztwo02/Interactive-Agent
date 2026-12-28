import {request, workspace as w} from './api.js'
import {node, el, icon, button, notice, ask} from './ui.js'

const sections = new Map()
const bus = typeof BroadcastChannel === 'function' ? new BroadcastChannel('ia-login') : null
let revision = 0
let previousFocus, current, cleanup = () => {}
const nameKey = () => 'ia_project_' + w.user.id
export const role = name => w.project?.roles.includes(name) === true
export const timestamp = value => value ? new Date(value).toLocaleString('zh-CN',{hour12:false}) : '未记录'
export const uuid = () => crypto.randomUUID()

function exit(clear=true) {
  if (clear) {
    for (const key of Object.keys(sessionStorage)) {
      if (key.startsWith('ia:') || key.startsWith('ia_project_')) sessionStorage.removeItem(key)
    }
  }
  document.querySelectorAll('dialog[open]').forEach(d => d.close())
  document.body.replaceChildren()
  location.reload()
}

document.addEventListener('ia-logout', () => exit())
bus?.addEventListener('message', () => { if (w.platform) exit() })

function showLogin(setup) {
  const form = el('loginForm')
  const field = key => form.elements.namedItem(key)
  el('gateTitle').textContent = setup ? '创建第一个个人账号' : '登录 Interactive Agent'
  el('gateHint').textContent = setup ? '此账号负责管理本机工作区。首次登录会创建订单示例项目。' : '使用本部署的个人账号，继续项目里的对话。'
  form.hidden = false
  el('displayLabel').hidden = !setup
  field('name').disabled = !setup
  field('name').required = setup
  field('password').autocomplete = setup?'new-password':'current-password'
  field('password').minLength = setup?12:1
  field('password').placeholder = setup?'至少 12 位字符':'输入个人密码'
  const submit = form.querySelector('button')
  submit.textContent = setup?'创建并进入工作区':'登录'
  field(setup?'name':'login').focus()
  form.onsubmit = async e => {
    e.preventDefault()
    if (submit.disabled) return
    submit.disabled = true
    el('gateError').textContent = ''
    try {
      const body = Object.fromEntries(new FormData(form))
      await request('/v2/auth/'+(setup?'setup':'login'), 'POST', body)
      form.reset()
      bus?.postMessage('changed')
      exit()
    } catch (err) {
      el('gateError').textContent = err.message
      field('password').focus()
      submit.disabled = false
    }
  }
}

export async function signOut() {
  try {
    await request('/v2/auth/logout','POST',{})
    bus?.postMessage('changed')
    exit()
  } catch (err) { notice(err.message) }
}

export function pane(title, description) {
  const wrap = node('section',null,'subsection')
  if (title) wrap.append(node('h3', title))
  if (description) wrap.append(node('p',description,'subtle'))
  return wrap
}

export function field(title, key, value='', options={}) {
  const label = node('label',title,'formField')
  const input = node(options.tag || 'input')
  if (options.type) input.type = options.type
  if (options.choices) {
    for (const [id,title] of options.choices) input.append(new Option(title,id))
  }
  input.name = key
  if (options.type !== 'file') input.value = value ?? ''
  input.required = options.required ?? true
  for (const k of ['min','max','minLength','maxLength','placeholder','autocomplete','accept','pattern','multiple']) {
    if (k in options) input[k] = options[k]
  }
  label.append(input)
  return label
}

export function check(title,key,checked=false,value='on') {
  const wrap = node('label',null,'checkLabel')
  const input = node('input')
  input.type='checkbox'
  input.name=key
  input.value=value
  input.checked=checked
  wrap.append(input,document.createTextNode(title))
  return wrap
}

export function form(fields, label, action) {
  const wrap = node('form',null,'projectForm')
  const submit = node('button',label,'primary')
  const error = node('p',null,'inlineError')
  error.setAttribute('role','alert')
  wrap.append(...fields,submit,error)
  wrap.onsubmit = async event => {
    event.preventDefault()
    if (submit.disabled) return
    error.textContent=''
    submit.disabled=true
    try {
      const data = new FormData(wrap)
      await action(Object.fromEntries(data), data, wrap)
    } catch (err) {
      error.textContent = err.message
      error.scrollIntoView({block:'nearest'})
    } finally { submit.disabled=false }
  }
  return wrap
}

export function row(title, caption, ...actions) {
  const line = node('div',null,'resourceRow')
  const primary = node('div')
  primary.append(node('strong',title))
  if (caption) primary.append(node('p',caption,'subtle'))
  line.append(primary)
  const side = node('div',null,'rowActions')
  side.append(...actions.filter(Boolean))
  if (side.childNodes.length) line.append(side)
  return line
}

export function disclosure(label,...items) {
  const more = node('details',null,'extra')
  more.append(node('summary',label),...items)
  return more
}

export function register(name, label, symbol, show, enabled = () => true) {
  sections.set(name, {label,symbol,show,enabled})
}

export function activePage() { return current?.name }

export function returnChat({focus=true}={}) {
  if (!current || !role('member')) return
  revision++
  cleanup()
  cleanup=()=>{}
  current=null
  el('sectionBody').replaceChildren()
  el('projectView').hidden=true
  el('content').hidden=false
  el('toggleTrace').hidden=false
  document.querySelectorAll('[data-section]').forEach(b => b.removeAttribute('aria-current'))
  document.title = el('title').textContent+' · Interactive Agent'
  if (focus) {
    // A closed mobile drawer can still have a layout box during its transition.
    const canFocus = b => b?.isConnected && !b.disabled && !b.closest('[inert],[hidden]') &&
      b.getClientRects().length && getComputedStyle(b).visibility==='visible'
    const trigger = [previousFocus,el('expand'),el('draft'),el('selectProject')].find(canFocus)
    trigger?.focus({preventScroll:true})
  }
  document.dispatchEvent(new Event('ia-chat'))
}

export async function showSection(name, args={}) {
  const section = sections.get(name)
  if (!section || !section.enabled()) return
  const epoch = ++revision
  if (el('shell').classList.contains('drawer')) previousFocus=el('expand')
  else if (!current) previousFocus=document.activeElement
  cleanup()
  cleanup=()=>{}
  current={name,args}
  document.dispatchEvent(new Event('ia-section'))
  el('content').hidden=true
  el('toggleTrace').hidden=true
  el('projectView').hidden=false
  el('toChat').hidden=!role('member')
  el('sectionLabel').hidden = Boolean(w.project)
  el('sectionLabel').textContent = w.project?.name || '个人账号'
  for (const b of document.querySelectorAll('[data-section]')) {
    if (b.dataset.section===name) b.setAttribute('aria-current','page')
    else b.removeAttribute('aria-current')
  }
  const title = node('h2',section.label)
  title.id='sectionHeading'
  title.tabIndex=-1
  const view = node('div',null,'projectBody')
  view.append(title)
  const pending = node('p','正在读取…','subtle')
  el('sectionBody').replaceChildren(view,pending)
  title.focus({preventScroll:true})
  el('projectView').scrollTop=0
  document.title = section.label+' · Interactive Agent'
  try {
    const finalizer = await section.show(view,args,()=>revision===epoch)
    if (typeof finalizer==='function') {
      if (revision===epoch) cleanup=finalizer
      else finalizer()
    }
  } catch (err) {
    if (epoch===revision) view.append(node('p',err.message,'inlineError'),button('重新读取',reloadSection))
  } finally { pending.remove() }
}

export function reloadSection() {
  if (current) return showSection(current.name,current.args)
}

export function switchProject(pid) {
  sessionStorage.setItem(nameKey(),pid)
  exit(false)
}

function diagnostics() {
  const body=pane()
  const detail=disclosure('项目运行状态',body)
  const latency=m=>m.samples
    ? m.samples+' 次 · 中位数 '+m.median_ms+' 毫秒 · P95 '+m.p95_ms+' 毫秒'
    : '最近一小时暂无样本'
  const backlog=q=>q.count+' 项'+(q.count?' · 最早一项已等 '+q.oldest_seconds+' 秒':'')
  const refresh=button('刷新',async()=>{
    if (refresh.disabled) return
    refresh.disabled=true
    try {
      const d=await request('/diagnostics')
      body.replaceChildren(row('采样时间',timestamp(d.sampled_at),refresh),
        row('会话',d.running_chats+' 个执行中 · '+d.paused_chats+' 个暂停 · '+d.expired_leases+' 个租约已过期'),
        row('待领取',backlog(d.pending)),row('排队中',backlog(d.queued)),
        row('Kafka 待投递',backlog(d.outbox)),
        row('待核查',d.uncertain_changes+' 个变更 · '+d.unknown_usage+' 次用量'),
        row('最近一小时',d.recent_index_failures+' 次资料处理失败，含暂时无法同步的任务'),
        row('发送至首段文字',latency(d.recent.first_delta)),
        row('工具调用',latency(d.recent.tool)),
        node('p','延迟取最近一小时内最多 '+d.recent.max_inputs+' 条输入。P95 表示 95% 的样本耗时不高于这个值。','subtle'))
    } catch(err) {
      body.replaceChildren(row('暂时无法读取',err.message,refresh))
    } finally { refresh.disabled=false }
  })
  body.append(node('p','正在读取项目状态…','subtle'))
  detail.ontoggle=()=>{ if(detail.open) refresh.click() }
  return detail
}

register('account','账号与项目','person', async view => {
  const p=w.project
  view.append(row(w.user.name, w.user.department+' · '+w.user.login,button('退出登录',signOut)))
  const passwords = form([
    field('当前密码','current','',{type:'password',autocomplete:'current-password',maxLength:128}),
    field('新密码','password','',{type:'password',autocomplete:'new-password',minLength:12,maxLength:128,placeholder:'至少 12 位字符'})
  ],'保存并重新登录',async data=>{
    await request('/v2/me/password','PUT',data)
    bus?.postMessage('changed')
    exit()
  })
  if (!w.readOnly) view.append(disclosure('修改个人密码',node('p','修改后，所有设备都需要重新登录。','subtle'),passwords))
  if (p) {
    const labels = {member:'成员',admin:'项目管理员',approver:'审批人'}
    view.append(row(p.name, p.roles.map(r=>labels[r]).join(' · ')))
  }
  if (w.user.owner && !w.readOnly) {
    const create = form([
      field('项目名称','name','',{maxLength:80}),
      field('项目编号','id','',{placeholder:'英文小写字母开头，例如 inventory',pattern:'[a-z][a-z0-9\\x2d]{0,47}'}),
      check('包含两份入门示例','examples')
    ],'创建并切换',async data => {
      const next = await request('/v2/projects','POST',{...data,examples:Boolean(data.examples)})
      switchProject(next.id)
    })
    const add = form([
      field('姓名','name'),field('部门','department'),
      field('登录名','login','',{minLength:2,autocomplete:'off'}),
      field('初始密码','password','',{type:'password',minLength:12,autocomplete:'new-password',placeholder:'至少 12 位字符'})
    ],'创建账号',async data => {
      await request('/v2/users','POST',data)
      notice('账号已创建。加入项目后即可使用。')
      reloadSection()
    })
    const people = (await request('/v2/users')).items
    const profiles = people.map(u=>row(u.name,u.department+' · '+u.login+(u.active?'':' · 已停用'),
      u.id===w.user.id ? null : button(u.active?'停用':'恢复',() => ask({
        title:(u.active?'停用':'恢复')+'个人账号',
        content:node('p',u.active?'将立即注销 '+u.name+' 的登录，正在处理的请求将失去授权。':'确认恢复 '+u.name+' 的登录权限？'),
        submit:u.active?'停用账号':'恢复账号',action:async()=>{
          await request('/v2/users/'+u.id,'PATCH',{active:!u.active})
          reloadSection()
        }
      }))))
    const deployment=pane('部署管理')
    deployment.append(disclosure('创建项目',create),disclosure('管理个人账号',...profiles,add))
    view.append(deployment)
  }
  if (!p) {
    view.append(node('p','你尚未加入项目。请联系项目管理员分配角色，之后刷新页面。','subtle'))
    return
  }
  const members=(await request('/members')).items
  const team=pane('项目成员')
  const labels={member:'成员',approver:'审批人',admin:'管理员'}
  function access(person) {
    const items = Object.entries(labels).map(([key,name])=>check(name,key,person?.roles.includes(key)))
    if (!person) items.unshift(field('输入已有的登录名','login'))
    return form(items,person?'保存角色':'加入项目',async data=>{
      const roles=Object.keys(labels).filter(k=>data[k])
      if (!person && !roles.length) throw new Error('请分配至少一个角色')
      await request('/members/'+ (person?.id || '@'+encodeURIComponent(data.login)),'PUT',
                    {roles,version:person?.version || 0})
      notice('已更新项目成员')
      reloadSection()
    })
  }
  for (const m of members) {
    const desc=m.name+' · '+(m.roles.map(k=>labels[k]).join('、')||'已移出')
    if (role('admin') && !w.readOnly && m.id!==w.user.id && m.active) team.append(disclosure(desc,access(m)))
    else team.append(row(m.name,(m.active?'':'已停用 · ')+m.roles.map(k=>labels[k]).join('、')))
  }
  if (role('admin') && !w.readOnly) team.append(disclosure('添加成员',access(null)))
  view.append(team)
  if (!role('admin')) return
  const limits=await request('/limits')
  const names={parallel:'同时推理上限',daily:'每日词元预算',request_limit:'单次预留上限',queue_limit:'每个会话等待上限',tool_limit:'每次输入的工具调用上限'}
  const quota=form(Object.entries(names).map(([k,label])=>field(label,k,limits[k],{type:'number',min:1})),
    '保存限额',async data=>{
      const values=Object.fromEntries(Object.keys(names).map(key=>[key,Number(data[key])]))
      await request('/limits','PUT',{...values,version:limits.version})
      notice('项目限额已更新')
      reloadSection()
    })
  const usage = await request('/usage?scope=project')
  const admin=pane('项目管理')
  const charges = pane('用量明细','缓存读取已计入输入，未上报的用量先保留预留额度。')
  for(const [k,v] of Object.entries(usage.totals)) {
    charges.append(row(({generation:'模型生成',embedding:'向量化',rerank:'重排序'})[k] || k,
      '输入 '+v.input_tokens+' · 输出 '+v.output_tokens+' · 待核查 '+v.unknown+' 次'))
  }
  for(const a of usage.items) {
    if(w.readOnly) {
      charges.append(row(a.attempt_id,'待核查 · '+a.model))
      continue
    }
    charges.append(disclosure('核对 '+a.attempt_id.slice(0,8)+' · '+a.model,
      node('p',a.attempt_id,'mono'),
      form([field('实际输入','input_tokens','',{type:'number',min:0}),
            field('实际输出','output_tokens','',{type:'number',min:0}),
            field('核对凭证编号','reference','',{minLength:3,placeholder:'使用推理网关或审计记录编号'})],
        '补记已核实用量',async data=>{
          await request('/usage/'+a.attempt_id+'/reconcile','POST',
            {...data,input_tokens:Number(data.input_tokens),output_tokens:Number(data.output_tokens)})
          notice('补记完成')
          reloadSection()
        })))
  }
  if(usage.has_more) charges.append(node('p','已列出最早的 200 条待核查请求，补记后会显示后续记录。','subtle'))
  if(!Object.keys(usage.totals).length) charges.append(node('p','当前项目还没有模型请求。','subtle'))
  const events=(await request('/audit')).items
  admin.append(diagnostics(),disclosure('额度与用量',charges,...(w.readOnly?[]:[quota])),
    disclosure('最近的审计记录',...events.map(e=>row(e.kind,timestamp(e.created_at)+' · '+e.target))))
  view.append(admin)
},()=>true)

export async function enter() {
  const entry = await request('/entry')
  if (!entry.platform) {
    el('gate').hidden=true
    el('shell').hidden=false
    return true
  }
  w.platform=true
  w.readOnly=entry.read_only
  if (entry.setup) {
    if (entry.local_setup) showLogin(true)
    else {
      el('gateTitle').textContent='等待管理员初始化'
      el('gateHint').textContent='首次使用需在部署环境运行 python -m backend.admin init。完成后，请刷新此页。'
      el('retryEntry').hidden=false
    }
    return false
  }
  let me
  try { me=await request('/v2/me') }
  catch(e) {
    if (e.status===401) { showLogin(false); return false }
    throw e
  }
  w.user=me
  w.csrf=me.csrf
  w.projects=(await request('/v2/projects')).items
  w.project=w.projects.find(p=>p.id===sessionStorage.getItem(nameKey())) || w.projects[0]
  el('gate').hidden=true
  el('shell').hidden=false
  el('shell').classList.add('projectMode')
  if(w.readOnly) {
    for(const id of ['new','examples','hint']) el(id).hidden=true
    el('draft').closest('.composer').hidden=true
    el('frozen').hidden=false
    el('welcome').querySelector('h2').textContent='恢复核查中'
  }
  el('environment').hidden=true
  el('account').hidden=false
  el('account').dataset.section='account'
  el('account').querySelector('span').textContent=me.name
  el('account').title='账号与项目'
  el('account').onclick=()=>showSection('account')
  el('toChat').onclick=()=>returnChat()
  if (w.project) {
    el('selectProject').replaceChildren(...w.projects.map(p=>new Option(p.name,p.id,false,p.id===w.project.id)))
    el('switcher').hidden=false
    el('selectProject').onchange=e=>switchProject(e.target.value)
    for(const [key,section] of sections) {
      if (key==='account'||!section.enabled()) continue
      const b=button('',()=>showSection(key))
      b.className=''
      b.append(icon(section.symbol),document.createTextNode(section.label))
      b.dataset.section=key
      el('projectLinks').append(b)
    }
    el('projectLinks').hidden=false
    const buttons=el('examples').querySelectorAll('button')
    const target=w.project.targets?.[0]
    const samples=[
      ['file','查项目手册',w.project.examples?'按项目手册，测试订单服务的副本调整有哪些要求？请给出原文。':'查找本项目的操作手册，列出关键步骤和出处。'],
      target ? ['box','检查测试服务','请核对 '+target+' 的就绪情况、上次退出原因和近期事件，只做诊断。'] :
        ['compose','梳理问题','请帮我找出以下问题还缺哪些信息，并列出需要验证的假设。\n'],
      ['compose','整理工作计划','请把这周的工作整理为优先级、负责人和验收条件。以下是我的笔记\n']
    ]
    buttons.forEach((b,i)=>{
      b.hidden=!samples[i]
      if(samples[i]){
        const [symbol,label,prompt]=samples[i]
        b.replaceChildren(icon(symbol),document.createTextNode(label))
        b.dataset.prompt=prompt
      }
    })
    for(const b of document.querySelectorAll('[data-source]')) b.hidden=b.dataset.source!=='sql'&&!role('admin')
  }
  if (!role('member')) {
    for(const id of ['toggleTrace','new','toggleHistory','history']) el(id).hidden=true
    document.querySelector('.search').hidden=true
    await showSection(role('approver')&&sections.has('changes')?'changes':'account')
    return false
  }
  return true
}

el('retryEntry').onclick=()=>location.reload()
document.addEventListener('keydown',e=>{
  if (e.key==='Escape' && current && !el('modal').open && !el('shell').classList.contains('drawer')) returnChat()
})
