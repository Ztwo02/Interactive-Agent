import {openSource} from './knowledge.js'
import {draftKeyAction, pendingPosts, sourcesFor} from './composer.js'
import {openChange, changeStatus, propose, preview} from './changes.js'
import {openInspector, closeInspector} from './inspector.js'
import {request, stream, workspace, scopedKey} from './api.js'
import {enter, returnChat, activePage, role, timestamp} from './project.js'
import {node, el, icon, button, notice, ask, info, format} from './ui.js'

const mobile = matchMedia('(max-width:820px)')
const traceOverlay = matchMedia('(max-width:1100px)')
const drafts = new Map()
const retries = pendingPosts()
const clock = new Intl.DateTimeFormat('zh-CN',{hour:'2-digit',minute:'2-digit',second:'2-digit',hour12:false})
const keyboard = /Mac|iPhone|iPad/.test(navigator.platform) ? '⌘' : 'Ctrl'
const statusText = {
  queued:'排队中',pending:'待领取',running:'执行中',guiding:'投递中',written:'已写入',
  echoed:'已回显',done:'已完成',continued:'已接续',failed:'失败',cancelled:'已取消',unknown:'待核查',rejected:'未写入'
}
const kindText = {message:'对话',guide:'补充',queue:'后续任务'}
const caution = ['unknown','failed','rejected']
const short = id => id?.slice(0,8) || '—'
const sessionPath = id => '/sessions/' + encodeURIComponent(id)
const getTitle = value => value?.trim() || '新对话'
const getStatus = r => statusText[r.status] || r.status
const current = () => chat?.runs.find(r => r.id === chat.active_run_id)
const guidable = () => current()?.can_guide && !chat.paused && !chat.stopping
let config, sessions = [], chat, sid = '', priority = 'now', submitting = false, stopRequested = ''
let feed, generation = 0, listVersion = 0, queueKey, traceCursor = 0, loaded = false
let connected = false, refreshBusy = false, refreshAgain = false, wake
const draft = el('draft')
function saveDraft(id,value) {
  if (!workspace.platform || !workspace.user) return
  const key=scopedKey('draft-'+id)
  if (value) sessionStorage.setItem(key,value)
  else sessionStorage.removeItem(key)
}
function savedDraft(id) { return workspace.platform && sessionStorage.getItem(scopedKey('draft-'+id)) || '' }

function openTrace(open, remember=true) {
  if (open) el('shell').classList.remove('drawer')
  el('trace').hidden = !open
  el('toggleTrace').setAttribute('aria-expanded',open)
  if (remember && !traceOverlay.matches) localStorage.setItem('ia_trace',open?'yes':'no')
  checkOverlay()
  if (open) {
    renderLogs()
    if (traceOverlay.matches) el('closeTrace').focus()
  }
}
function checkOverlay() {
  const nav = mobile.matches && el('shell').classList.contains('drawer')
  const log = traceOverlay.matches && !el('trace').hidden
  el('shade').hidden = !(nav || log)
  document.querySelector('main').inert = nav || log
  el('rail').inert = log || (mobile.matches && !nav)
}
function rail(open) {
  if (mobile.matches) {
    if (open) openTrace(false, false)
    el('shell').classList.toggle('drawer',open)
  } else {
    el('shell').classList.toggle('fold',!open)
    localStorage.setItem('ia_rail',open?'yes':'no')
  }
  checkOverlay()
  el(open?'collapse':'expand').focus()
}
function closeOverlay() {
  if (el('shell').classList.contains('drawer')) rail(false)
  else if (traceOverlay.matches && !el('trace').hidden) {
    openTrace(false)
    el('toggleTrace').focus()
  }
}
el('collapse').onclick = () => rail(false)
el('expand').onclick = () => rail(true)
el('toggleTrace').onclick = () => openTrace(el('trace').hidden)
el('closeTrace').onclick = () => { openTrace(false); el('toggleTrace').focus() }
el('shade').onclick = closeOverlay
mobile.onchange = () => { el('shell').classList.remove('drawer'); checkOverlay() }
traceOverlay.onchange = () => openTrace(!traceOverlay.matches && localStorage.getItem('ia_trace')==='yes',false)
el('shell').classList.toggle('fold',localStorage.getItem('ia_rail')==='no')
traceOverlay.onchange()

function showError(error) {
  notice(error.message)
}
function environment() {
  if (!config) return start()
  const body = node('div')
  body.append(info({
    '模型':config.mode==='demo'?'未调用模型':config.model,
    '会话存储':config.storage==='mysql'?'MySQL':'SQLite',
    'Redis':config.redis?'已配置':'未配置', 'Kafka':config.kafka?'已配置':'未配置',
    '会话 ID': sid || null
  }))
  if (config.mode==='demo') body.append(node('p','离线演练由本地规则生成回答，不消耗模型额度。'))
  ask({title:'运行环境',content:body,submit:'知道了'})
}
el('model').onclick = environment
el('environment').onclick = environment

function renderHistory() {
  const q = el('find').value.toLowerCase().trim()
  const show = Boolean(q) || localStorage.getItem('ia_history')!=='no'
  el('toggleHistory').setAttribute('aria-expanded',show)
  el('toggleHistory').hidden = Boolean(q)
  el('history').hidden = !show
  const visible = sessions.filter(x => getTitle(x.title).toLowerCase().includes(q))
  const buttons = visible.map(x => {
    const b = button('',() => select(x.id))
    b.append(icon('chat'),node('span',getTitle(x.title)))
    b.title = getTitle(x.title)
    if (x.id===sid && !activePage()) b.setAttribute('aria-current','page')
    if (x.paused) b.append(node('small','暂停','warn'))
    else if (x.active_run_id) b.append(node('i',null,'pulse'))
    return b
  })
  el('history').replaceChildren(...(buttons.length ? buttons : [node('p',q?'没有匹配的对话':'还没有对话')]))
}
el('find').oninput = renderHistory
el('toggleHistory').onclick = () => {
  localStorage.setItem('ia_history',el('history').hidden ? 'yes' : 'no')
  renderHistory()
}
async function list() {
  const seq = ++listVersion
  const response = await request('/sessions')
  if (seq !== listVersion) return
  if (JSON.stringify(sessions) !== JSON.stringify(response.items) || !sessions.length) {
    sessions = response.items
    renderHistory()
  }
}
function select(id, snapshot=null) {
  returnChat({focus:false})
  if (mobile.matches && el('shell').classList.contains('drawer')) rail(false)
  if (sid===id && id && chat) return
  closeInspector()
  drafts.set(sid,draft.value)
  const epoch = ++generation
  feed?.abort()
  feed = null
  clearTimeout(wake)
  wake = null
  connected = refreshBusy = refreshAgain = false
  queueKey = ''
  traceCursor = 0
  loaded = !id
  stopRequested = ''
  chat = snapshot
  sid = id
  const storage=workspace.platform?sessionStorage:localStorage
  if (id) storage.setItem(scopedKey('session'),id)
  else storage.removeItem(scopedKey('session'))
  draft.value = drafts.get(id) || savedDraft(id)
  retries.restore(id)
  priority = 'now'
  hideChoices()
  for (const name of ['thread','runs','events','queue']) el(name).replaceChildren()
  renderHistory()
  paint(true)
  if (id) {
    refresh().then(() => {
      if (epoch===generation && sid) connect(epoch)
    })
  } else if (!mobile.matches) draft.focus()
}
el('new').onclick = () => { el('find').value=''; select(''); draft.focus() }

async function connect(epoch) {
  if (epoch !== generation) return
  feed = new AbortController()
  try {
    await stream(sessionPath(sid)+'/stream?after='+(chat?.cursor || 0),feed.signal,() => {
      if (epoch!==generation || wake) return
      wake = setTimeout(() => { wake=null; refresh() },120)
    },() => {
      if (epoch!==generation) return
      connected = true
      el('live').textContent = '实时'
    })
  } catch { /* periodic snapshots continue below */ }
  if (epoch!==generation) return
  connected = false
  el('live').textContent = '轮询'
  setTimeout(() => connect(epoch),3000)
}
async function refresh() {
  if (!sid) return
  if (refreshBusy) { refreshAgain = true; return }
  const epoch = generation
  refreshBusy = true
  try {
    const next = await request(sessionPath(sid))
    if (epoch!==generation) return
    const firstLoad = !loaded
    loaded = true
    if (firstLoad || JSON.stringify(chat) !== JSON.stringify(next)) {
      const headerChanged = !chat || next.title!==chat.title || next.active_run_id!==chat.active_run_id || next.paused!==chat.paused
      if (workspace.platform && next.runs.some(r=>r.restricted && !chat?.runs.find(x=>x.id===r.id)?.restricted)) {
        logVersion++
        eventRequest=null
        traceCursor=0
        el('events').replaceChildren()
        el('runs').replaceChildren()
        closeInspector()
        document.querySelector('dialog[open]')?.close()
      }
      chat = next
      paint(firstLoad)
      if (headerChanged) list().catch(showError)
    }
  } catch (e) {
    if (epoch!==generation) return
    if (workspace.platform && [401,403,404].includes(e.status)) document.dispatchEvent(new Event('ia-logout'))
    else if (e.status===404) select('')
    if (!loaded || e.status===401) showError(e)
    else el('live').textContent = '连接中断'
  } finally {
    if (epoch===generation) {
      refreshBusy = false
      if (refreshAgain) { refreshAgain = false; refresh() }
    }
  }
}
setInterval(() => {
  if (document.hidden || !config) return
  if (!connected || chat?.active_run_id || !loaded || chat?.queue.length) refresh()
},1650)
setInterval(() => {
  if (!document.hidden && config) {
    list().catch(showError)
    refresh()
  }
},14000)
document.addEventListener('visibilitychange',() => {
  if (!document.hidden && config) { refresh(); list().catch(showError) }
})

const scroll = el('scroll')
function nearEnd() { return scroll.scrollHeight - scroll.scrollTop - scroll.clientHeight < 90 }
function latest() { scroll.scrollTop = scroll.scrollHeight; el('jump').hidden=true }
el('jump').onclick = latest
scroll.onscroll = () => { el('jump').hidden = nearEnd() }
function inspect(id) {
  openTrace(true)
  const record = el('run-'+id)
  if (record) { record.open=true; record.scrollIntoView({block:'nearest'}) }
}
function renderEvidence(article, run) {
  const tools=run.tools||[]
  const changes=run.changes||[]
  const key=JSON.stringify([tools,changes])
  const old=article.querySelector('.proof')
  if (old?.dataset.key===key) return
  const expanded=new Set(Array.from(old?.querySelectorAll('details[open]')||[],d=>d.dataset.step))
  old?.remove()
  if(!tools.length&&!changes.length) return
  const content=node('div',null,'proof')
  content.dataset.key=key
  const proposed=new Set(tools.filter(t=>t.evidence?.preview_id).map(t=>t.evidence.observation?.target))
  const prepared=new Set()
  const {references,modes}=sourcesFor(tools)
  // Pi may inspect the cluster before it opens the manual. Keep citations first.
  references.forEach(({id,short,title},index)=>{
    const label='来源 '+(index+1)+(short?' · '+short:'')
    const source=button('',()=>openSource(id))
    source.append(icon('file'),node('span',label,'sourceLabel'))
    source.title=title?'打开原文 · '+title:'打开'+label+' 的原文'
    source.setAttribute('aria-label','来源 '+(index+1)+(title?' · '+title:''))
    content.append(source)
  })
  if (modes.length) content.append(node('span',modes.join('、'),'subtle retrievalMode'))
  const verbs={knowledge_search:'查项目资料',knowledge_open:'读取原文',ops_inspect:'核对现场',ops_check_scale:'检查副本范围',change_preview:'准备变更预览',maintenance_window:'查询维护窗口'}
  for (const t of tools) {
    const label=verbs[t.name]||t.name
    if (t.status==='running') content.append(node('p','正在'+label+'…','subtle'))
    if (t.error) content.append(node('p',label+' · '+t.error,'warn'))
    const windowInfo=t.evidence?.window
    if(windowInfo) {
      const state={open:'开放',closed:'关闭',unknown:'未知'}[windowInfo.state]
      const detail=node('details')
      detail.dataset.step=t.step_id
      detail.open=expanded.has(t.step_id)
      detail.append(node('summary',windowInfo.target+' · 维护窗口'+state),
        node('p','内网维护日历 · 采样于 '+timestamp(windowInfo.sampled_at),'subtle'),
        node('p','仅供排期参考，执行变更仍需审批。'))
      content.append(detail)
    }
    const obs=t.evidence?.observation
    if(obs) {
      const detail=node('details')
      detail.dataset.step=t.step_id
      detail.open=expanded.has(t.step_id)
      detail.append(node('summary',obs.target+' · '+obs.ready+'/'+obs.replicas+' 就绪 · 查看现场'),
        node('p',obs.resource+' · 采样于 '+timestamp(obs.sampled_at),'subtle'))
      for (const p of obs.pods) {
        detail.append(node('p',p.name,'mono'),node('p',(p.ready?'就绪':'未就绪')+' · 重启 '+p.restarts+' 次 · '+
          (p.recent_exits.map(x=>x.reason+' ('+x.exitCode+')').join('、')||'无上次退出记录')))
      }
      detail.append(node('p','自动扩缩容'+(obs.autoscaling?'已接管':'未接管')+' · 服务就绪端点 '+obs.serving))
      if(obs.events?.length) {
        detail.append(node('h4','历史事件'))
        obs.events.forEach(e=>detail.append(node('p',timestamp(e.time)+' · '+e.reason,'subtle')))
      }
      content.append(detail)
      if(workspace.project.writable?.includes(obs.target)&&!workspace.readOnly&&!t.evidence.preview_id&&
          !proposed.has(obs.target)&&!prepared.has(obs.target)&&!changes.some(x=>x.target===obs.target)) {
        const b=button('准备变更',()=>propose(run.id,obs.target))
        b.title='只预览 '+obs.target+' 的操作和审批人'
        content.append(b)
        prepared.add(obs.target)
      }
    }
    const pid=t.evidence?.preview_id
    if(pid&&!changes.some(x=>x.preview===pid)) {
      content.append(button('核对变更预览',()=>preview(pid)))
    }
  }
  for(const item of changes) {
    const link=button(item.label+'申请 · '+item.target+' · '+changeStatus(item.status),()=>openChange(item.id))
    link.prepend(icon('approval'))
    content.append(link)
  }
  article.querySelector('.answerMeta').before(content)
}
function renderThread() {
  const orderTime = r => r.status==='pending' ? Infinity : Date.parse(r.started_at || r.created_at)
  const runs = chat?.runs.filter(r => r.status!=='queued' && r.text)
    .sort((a,b) => orderTime(a) - orderTime(b)) || []
  const visible = new Set(runs.map(r => r.id))
  for (const article of [...el('thread').children]) {
    if (!visible.has(article.dataset.id)) article.remove()
  }
  const rounds = new Map()
  for (const [index, r] of runs.entries()) {
    if (r.kind!=='guide') rounds.set(r.id,rounds.size+1)
    let article = el('msg-'+r.id)
    // A rejected guide can return later as an ordinary queue item with the same ID.
    if (article && (article.dataset.kind!==r.kind || article.dataset.host!==(r.host_run_id || ''))) {
      article.remove()
      article=null
    }
    if (!article) {
      article = node('article')
      article.id = 'msg-'+r.id
      article.dataset.id = r.id
      article.dataset.kind = r.kind
      article.dataset.host = r.host_run_id || ''
      const prompt = node('div',r.text,'prompt')
      if (r.kind==='guide') {
        const host = rounds.get(r.host_run_id)
        const label = host ? '补充至第 '+host+' 轮' : '补充至 '+short(r.host_run_id)
        article.append(node('div',label+' · '+r.priority,'promptTag'))
      }
      const response = node('div',null,'response')
      const logo = node('img')
      logo.alt = 'Interactive Agent'
      logo.src = '/assets/mark.svg'
      const meta = node('div',null,'answerMeta')
      const view = button('查看运行记录',() => inspect(r.id),'activity')
      const copy = button('复制回答',async () => {
        try {
          const answer = chat.runs.find(x => x.id===r.id)?.answer
          if (answer) await navigator.clipboard.writeText(answer)
          notice('回答已复制')
        } catch { notice('浏览器不允许复制，请选中文字复制') }
      },'copy')
      meta.append(node('time',clock.format(new Date(r.created_at))),node('span'),view,copy)
      const name = node('strong','Interactive Agent','agentName')
      response.append(logo,name,node('div',null,'answer'),node('div',null,'errorText'),meta)
      article.append(prompt,response)
      el('thread').insertBefore(article,el('thread').children[index] || null)
    }
    if (el('thread').children[index]!==article) {
      el('thread').insertBefore(article,el('thread').children[index] || null)
    }
    const key = JSON.stringify([r.text,r.answer,r.status,r.error,r.continued_by,r.tools,r.restricted,r.changes])
    if (article.rendered === key) continue
    article.rendered = key
    article.querySelector('.prompt').textContent = r.text
    if (r.restricted && el('modal').open && el('modalBody').querySelector('[data-reference]')) el('modal').close()
    const output = article.querySelector('.answer')
    if (r.answer) output.replaceChildren(format(r.answer))
    else if (r.continued_by) output.replaceChildren(button('已由下一条补充继续回答',()=>{
      el('msg-'+r.continued_by)?.scrollIntoView({block:'center'})
    }))
    else if (!['failed','cancelled','unknown','rejected','done'].includes(r.status)) {
      output.replaceChildren(node('span',r.status==='running'?'正在生成…':getStatus(r),'pendingText'))
    } else output.replaceChildren()
    article.querySelector('.errorText').textContent = r.error || ''
    const label = article.querySelector('.answerMeta span')
    label.textContent = getStatus(r)
    label.classList.toggle('warn',caution.includes(r.status))
    article.querySelector('.answerMeta button:last-child').hidden = !r.answer || Boolean(r.restricted)
    if (workspace.platform) renderEvidence(article,r)
  }
}

async function change(path, method, data) {
  const epoch = generation
  try {
    await request(sessionPath(sid)+path,method,data)
  } finally {
    if (epoch===generation) await refresh()
  }
}
function editQueued(r, version) {
  const field = node('textarea')
  field.value = r.text
  field.rows = 5
  field.maxLength = 16000
  ask({title:'编辑排队消息', field, submit:'保存',
    action:async text => {
      try {
        await change('/queue/'+r.id, 'PATCH',{text,version})
      } catch (e) {
        if (e.status===409 && chat?.queue.includes(r.id)) {
          version = chat.version
          const updated = chat.runs.find(item => item.id===r.id)
          throw new Error('队列已变化。现有内容为「'+updated.text+'」。请核对后再次保存。')
        }
        throw e
      }
    }})
}
function renderQueue() {
  const ids = chat?.queue || []
  const paused = Boolean(chat?.paused)
  el('waiting').hidden = !ids.length && !paused
  el('paused').hidden = !paused
  el('resume').hidden = !paused || workspace.readOnly
  el('toggleQueue').querySelector('span').textContent = '排队中 · '+ids.length
  const data = ids.map(id => chat.runs.find(r => r.id===id))
  const key = JSON.stringify([ids,chat?.version,data.map(r=>r.text),guidable(),priority,submitting,retries.has(sid)])
  if (key===queueKey) return
  queueKey = key
  const version = chat?.version
  function move(i,step) {
    const run_ids = ids.slice()
    run_ids.splice(i+step,0,...run_ids.splice(i,1))
    change('/queue/reorder','POST',{run_ids,version}).catch(showError)
  }
  const items = data.map((r,i) => {
    const item = node('li')
    const name = node('span',r.text,'queueText')
    name.title = r.text
    if (workspace.readOnly) {
      item.append(node('span',i+1),name)
      return item
    }
    const convert = button('转引导',() => {
      const key = uuid()
      const data = {target_run_id:chat.active_run_id,priority,run_id:r.id,version}
      ask({title:'将排队消息改为引导？',submit:'确认引导',
        content:node('p','将以 '+priority+' 补充给当前任务，这条消息将移出队列。'),
        action:() => submit({sid,path:'/guidance',data,key})})
    })
    convert.disabled = !guidable() || submitting || retries.has(sid)
    convert.title = convert.disabled ? '当前任务暂不接受引导' : '以 '+priority+' 引导当前任务'
    const up = button('上移',() => move(i,-1),'up')
    const down = button('下移',() => move(i,1),'down')
    up.disabled = i===0
    down.disabled = i===data.length-1
    const remove = button('撤回',() => {
      ask({title:'撤回这条消息？',content:node('p',r.text),submit:'撤回',
        action:() => change('/queue/'+r.id+'?version='+version,'DELETE')})
    },'trash')
    item.append(node('span',i+1),name,convert,button('编辑',() => editQueued(r,version),'pen'),up,down,remove)
    return item
  })
  el('queue').replaceChildren(...items)
}
el('toggleQueue').onclick = () => {
  el('queue').hidden = !el('queue').hidden
  el('toggleQueue').setAttribute('aria-expanded',!el('queue').hidden)
}
el('resume').onclick = () => {
  const version = chat.version
  const field=workspace.platform?node('input'):null
  if (field) { field.placeholder='写下核查依据'; field.maxLength=256; field.setAttribute('aria-label','核查依据') }
  ask({title:'恢复队列前请核查',submit:'确认并继续',
    field,
    content:node('p','上一轮的执行结果无法确定。请先检查运行记录，并确认原执行器已经停止。继续后只会处理等待中的消息。'),
    action:review => change('/queue/resume','POST',{version,...(review?{review}:{})})})
}
el('stop').onclick = async () => {
  const run_id = chat.active_run_id
  stopRequested = run_id
  updateTools()
  try { await change('/stop','POST',{run_id}) }
  catch (e) { stopRequested=''; showError(e); updateTools() }
}
el('rename').onclick = () => {
  const field = node('input')
  field.maxLength = 120
  field.value = chat.title
  ask({title:'重命名对话',field,submit:'保存',action:title => change('','PATCH',{title})})
}

let eventRequest, logVersion=0
async function readEvents() {
  if (!sid || eventRequest===generation || traceCursor>=chat?.cursor) return
  const epoch = generation
  const version = logVersion
  eventRequest = epoch
  try {
    while (epoch===generation && !el('trace').hidden && traceCursor<chat?.cursor) {
      const page = await request(sessionPath(sid)+'/events?after='+traceCursor)
      if (epoch!==generation || version!==logVersion || !page.items.length) return
      for (const e of page.items) {
        if (e.id<=traceCursor) continue
        traceCursor=e.id
        const row=node('details')
        const heading=node('summary')
        heading.append(node('time',clock.format(new Date(e.created_at))), '  '+e.kind+'  '+short(e.run_id))
        row.append(heading)
        row.ontoggle = () => {
          if (row.open && row.childElementCount===1) row.append(node('pre',JSON.stringify(e,null,2)))
        }
        el('events').prepend(row)
      }
    }
  } catch (e) {
    if (generation===epoch) showError(e)
  } finally {
    if (generation===epoch && version===logVersion) eventRequest=null
  }
}
function renderLogs() {
  if (el('trace').hidden) return
  const list = chat?.runs || []
  el('traceEmpty').hidden = list.length>0
  el('inspect').hidden = !list.length
  el('streamHead').hidden = !list.length
  el('live').textContent = connected ? '实时' : '轮询'
  for (const r of list) {
    let row = el('run-'+r.id)
    if (!row) {
      row = node('details')
      row.id='run-'+r.id
      row.open = list.length===1
      row.append(node('summary'),node('div',null,'runText'),node('dl'))
      el('runs').prepend(row)
    }
    const hash = JSON.stringify([r.text,r.status,r.kind,r.priority,r.host_run_id,r.after_run_id,r.worker_id,r.input_tokens,r.output_tokens,r.error,r.attempts,r.continued_by])
    if (row.rendered===hash) continue
    row.rendered = hash
    row.firstChild.replaceChildren(
      node('span',getStatus(r),caution.includes(r.status)?'warn':''),
      (kindText[r.kind] || r.kind)+' '+(r.priority || '')+' · '+short(r.id))
    row.children[1].textContent = r.text || '已撤回'
    row.querySelector('dl').replaceWith(info({
      'Run ID':r.id,
      '宿主 Run ID':r.host_run_id===r.id?null:r.host_run_id,
      '等待释放':r.after_run_id,
      '执行容器 / 实例':r.worker_id || '尚未分配',
      '接续回答':r.continued_by,
      '生成输入 / 输出 Token':config?.mode==='demo'?'离线演练，无模型调用':
        r.status==='queued'?'等待中，未发起请求':(r.input_tokens ?? '未知')+' / '+(r.output_tokens ?? '未知'),
      '异常':r.error || null
    }))
    row.querySelector('.attempts')?.remove()
    if (r.attempts?.length) {
      const list=node('div',null,'attempts')
      r.attempts.forEach((a,i)=>{
        const detail=node('details')
        const kind=({embedding:'向量化',generation:'生成',rerank:'重排'})[a.kind]||'请求'
        detail.append(node('summary',kind+' '+(i+1)+' · '+(a.metering==='unknown'?'待核查':a.duration_ms==null?'进行中':a.duration_ms+' ms')),
          info({'模型':a.model,'步骤':a.step_id,'推理请求':a.attempt_id,'输入 / 输出':(a.input_tokens??'未知')+' / '+(a.output_tokens??'未知'),
                '缓存读取':a.cache_read,'状态':a.outcome}))
        list.append(detail)
      })
      row.append(list)
    }
  }
  readEvents()
}
el('inspect').onclick = () => {
  if (chat?.runs.length) openInspector(sid,chat.title,config)
}

function paint(initial=false) {
  const follow = initial || nearEnd()
  const title = getTitle(chat?.title || sessions.find(x=>x.id===sid)?.title)
  if (el('inspector').hidden && !activePage()) document.title = title+' · Interactive Agent'
  el('title').textContent = title
  el('rename').hidden = !chat || workspace.readOnly
  el('content').classList.toggle('start', !chat?.runs.length && !chat?.paused)
  renderThread()
  renderLogs()
  renderQueue()
  updateTools()
  sizeDraft()
  if (follow) latest()
}
function updateTools() {
  const active = current()
  const busy = Boolean(active)
  const waiting = busy || chat?.paused
  const pending = retries.has(sid)
  const stopping = busy && (chat.stopping || stopRequested===chat.active_run_id)
  const locked = !loaded || !config || submitting || pending
  draft.disabled = !loaded || !config
  draft.readOnly = submitting || pending || workspace.readOnly
  draft.placeholder = chat?.runs.length ? '继续对话…' :
    config?.mode==='demo' ? '选择下方示例，编辑后发送…' : '输入问题，或描述一项任务…'
  el('uncertain').hidden = !pending
  el('retry').disabled = el('dismiss').disabled = submitting
  const empty = !draft.value.trim()
  const last = chat?.runs.at(-1)
  el('brief').hidden = config?.mode!=='demo' || locked || waiting || !empty ||
    last?.status!=='done' || !last.text.includes('加购') || !last.answer.startsWith('| 指标 |')
  el('send').disabled = locked || empty || workspace.readOnly
  const label = waiting ? '排队发送' : '发送'
  el('send').title = label
  el('send').setAttribute('aria-label',label)
  el('busyTools').hidden = !busy
  el('enqueue').disabled = locked || empty
  for (const b of document.querySelectorAll('[data-priority]')) {
    b.disabled = locked || !guidable() || empty || stopping
    b.title = !guidable() ? '执行器暂未准备好' : empty ? '请先输入消息' : '发送本条补充'
  }
  el('progress').hidden = !busy
  el('stop').disabled = stopping
  el('active').textContent = stopping ? '正在停止…' : active?.status==='pending' ? '正在连接执行器…' : '正在处理'
  el('hint').textContent = waiting && !empty
    ? 'Enter 完成后发送'+(guidable() ? '，'+keyboard+' + Enter 补充当前任务' : '')
    : 'Enter 发送，Shift + Enter 换行'
  if (!busy) hideChoices()
}
function sizeDraft() {
  draft.style.height='auto'
  draft.style.height=draft.scrollHeight+'px'
}
function hideChoices() {
  el('choices').hidden = true
  el('priorityToggle').setAttribute('aria-expanded',false)
}
el('priorityToggle').onclick = () => {
  const show = el('choices').hidden
  el('choices').hidden = !show
  el('priorityToggle').setAttribute('aria-expanded',show)
  if (show && !draft.value.trim()) notice('输入内容后可选择发送方式',1800)
}
for (const b of document.querySelectorAll('[data-priority]')) b.onclick = () => {
  priority = b.dataset.priority
  send(true)
}
el('enqueue').onclick = () => send(false)
document.addEventListener('click',e => { if (!e.target.closest('#busyTools')) hideChoices() })
document.addEventListener('focusin',e => { if (!e.target.closest('#busyTools')) hideChoices() })
document.addEventListener('keydown',e => {
  if (e.key!=='Escape' || el('modal').open || !el('inspector').hidden) return
  if (!el('choices').hidden) { hideChoices(); el('priorityToggle').focus() }
  else closeOverlay()
})
for (const b of document.querySelectorAll('[data-prompt]')) b.onclick = () => {
  if (draft.disabled || draft.readOnly) return
  draft.value = b.dataset.prompt
  draft.focus()
  draft.dispatchEvent(new Event('input'))
}
draft.oninput = () => { saveDraft(sid,draft.value); sizeDraft(); updateTools() }
draft.onkeydown = e => {
  const action=draftKeyAction(e,chat?.active_run_id)
  if (action==='guide') { priority='now'; send(true) }
  if (action==='send') el('send').click()
}
function uuid() {
  if (crypto.randomUUID) return crypto.randomUUID()
  return Array.from(crypto.getRandomValues(new Uint8Array(16)),b=>b.toString(16).padStart(2,'0')).join('')
}
async function submit(intent) {
  if (!intent || submitting || sid!==intent.sid || workspace.readOnly) return
  submitting=true
  updateTools()
  try {
    if (!intent.sid) {
      const epoch = generation
      const created = await request('/sessions','POST',{title:'新对话'})
      if (generation!==epoch) { list().catch(showError); return }
      intent.sid=created.id
      drafts.set(created.id,draft.value)
      saveDraft('', '')
      saveDraft(created.id,draft.value)
      select(created.id)
      drafts.delete('')
    }
    retries.save(intent)
    const result = await request(sessionPath(intent.sid)+intent.path,'POST',intent.data,intent.key)
    retries.delete(intent.sid)
    if (!intent.data.run_id) {
      drafts.delete(intent.sid)
      saveDraft(intent.sid,'')
      if (sid===intent.sid) draft.value=''
    }
    if (sid===intent.sid) {
      await refresh()
      latest()
      if (result.status==='queued') {
        el('queue').hidden=false
        el('toggleQueue').setAttribute('aria-expanded',true)
        notice('已加入队列')
      }
    }
    list().catch(showError)
  } catch (e) {
    if (intent.sid && (!e.status || e.status>=500)) retries.uncertain(intent)
    else retries.delete(intent.sid)
    if (sid===intent.sid && e.status===409) await refresh()
    if (el('modal').open) throw e
    showError(e)
  } finally {
    submitting=false
    updateTools()
    renderQueue()
    sizeDraft()
  }
}
function send(guide) {
  const text=draft.value.trim()
  if (submitting || workspace.readOnly || !text || retries.has(sid)) return
  if (guide && !guidable()) { notice('当前任务暂未准备好，请稍后再试'); return }
  hideChoices()
  const data=guide?{text,priority,target_run_id:chat.active_run_id}:{text}
  submit({sid,path:guide?'/guidance':'/messages',data,key:uuid()})
}
el('send').onclick = () => send(false)
el('retry').onclick = () => submit(retries.get(sid))
el('dismiss').onclick = () => {
  retries.delete(sid)
  updateTools()
  renderQueue()
  notice('再次提交前请检查当前对话，避免重复执行。')
}
async function loadConfig() {
  config=await request('/config')
  const label = config.mode==='demo' ? '离线演练' : config.model
  el('demoIntro').hidden = config.mode!=='demo'
  el('model').querySelector('span').textContent = label
  el('model').title=label+' · 查看运行环境'
  const now = config.mode==='demo' ? '立即补充' : '当前步骤后补充'
  const next = config.mode==='demo' ? '下一步补充' : '本轮结束后补充'
  document.querySelector('[data-priority=now] span').textContent = now
  document.querySelector('[data-priority=next] span').textContent = next
}
async function start() {
  try {
    if (!await enter()) return
    await loadConfig()
    await list()
    const last=(workspace.platform?sessionStorage:localStorage).getItem(scopedKey('session'))
    select(sessions.some(s=>s.id===last) ? last : workspace.readOnly ? sessions[0]?.id || '' : '')
  } catch (e) {
    if (!el('gate').hidden) {
      el('gateError').textContent=e.message
      el('retryEntry').hidden=false
      return
    }
    config = null
    el('model').querySelector('span').textContent='重新连接'
    showError(e)
  }
}
document.addEventListener('ia-section',()=>{
  renderHistory()
  if (mobile.matches) rail(false)
  openTrace(false,false)
})
document.addEventListener('ia-chat',()=>{ renderHistory(); sizeDraft(); if(sid) refresh() })
start()
