// Read-only snapshots. Keep chat mounted so a draft and scroll position survive the round trip.
import {request} from './api.js'
import {el, node, icon, button, notice} from './ui.js'

const links = [...document.querySelectorAll('[data-source]')]
const time = new Intl.DateTimeFormat('zh-CN', {hour:'2-digit', minute:'2-digit', second:'2-digit', hour12:false})
const stamp = new Intl.DateTimeFormat('zh-CN', {month:'2-digit', day:'2-digit', hour:'2-digit',
  minute:'2-digit', second:'2-digit', hour12:false})
const clock = v => v == null ? '—' : time.format(new Date(v))
const date = v => v ? stamp.format(new Date(v)) : '—'
const brief = v => v?.slice(0,8) || '—'
const podName = r => r.worker_id?.split('/')[0]
const count = n => n == null ? '—' : n.toLocaleString('zh-CN')
const dbName = () => scope.config.storage==='mysql' ? 'MySQL' : 'SQLite'
let scope, view, tab, version = 0

function status(value, ok, warn=false) {
  const label = node('span', value, 'dataStatus')
  if (ok) label.classList.add('good')
  else if (warn) label.classList.add('warn')
  return label
}
const runStatus = r => status(r.status,r.status==='done',['failed','rejected','unknown'].includes(r.status))

function details(name, fields) {
  const panel = node('section',null,'dataDetails')
  const list = node('dl')
  panel.append(node('h2',name),list)
  for (const [k,v] of Object.entries(fields)) {
    if (v===null || v===undefined || v==='') continue
    const field = node('div')
    const value = node('dd',String(v))
    if (String(v).length>=24) {
      const copy = button('复制'+k,async () => {
        try { await navigator.clipboard.writeText(String(v)); notice(k+' 已复制',1500) }
        catch { notice('未能访问剪贴板，请选中文本复制') }
      },'copy')
      value.append(copy)
    }
    field.append(node('dt',k),value)
    list.append(field)
  }
  return panel
}

// A row's first cell is a real button. Keyboard users can inspect the same data as pointer users.
function grid({title, headers, rows, cells, inspect, empty, initial=0, filter}) {
  const pageSize=matchMedia('(max-height:720px)').matches ? 4 : 5
  const block = node('div',null,'dataGrid')
  const top = node('div',null,'gridTools')
  const table = node('table')
  table.setAttribute('aria-label',title)
  const head = table.createTHead().insertRow()
  for (const label of headers) {
    const th = node('th',label)
    th.scope='col'
    head.append(th)
  }
  const body = table.createTBody()
  const scroll = node('div',null,'gridScroll')
  const emptyText = node('p',empty || '暂无记录','dataEmpty')
  const selected = node('div')
  const range = node('span')
  const prev = button('上一页',() => go(offset-pageSize),'back')
  const next = button('下一页',() => go(offset+pageSize),'forward')
  const toggle = node('label')
  const check = node('input')
  check.type='checkbox'
  if (filter) {
    check.onchange = () => go(0)
    toggle.append(check,'隐藏文本片段')
  }
  top.append(toggle,range,prev,next)
  scroll.append(table)
  block.append(top,scroll,emptyText,selected)
  let offset
  function go(index) {
    const data = filter && check.checked ? rows.filter(filter) : rows
    const total = data.length
    offset = Math.max(0,Math.floor(index/pageSize)*pageSize)
    top.hidden = !filter && total<=pageSize
    prev.hidden=next.hidden=total<=pageSize
    prev.disabled=offset===0
    next.disabled=offset+pageSize>=total
    range.textContent = total ? (offset+1)+'–'+Math.min(offset+pageSize,total)+' / '+total : '0 条'
    body.replaceChildren()
    selected.replaceChildren()
    scroll.hidden = !total
    emptyText.hidden = Boolean(total)
    for (const [i,r] of data.slice(offset,offset+pageSize).entries()) {
      const row=body.insertRow()
      const select=() => {
        const last=body.querySelector('[aria-current]')
        last?.removeAttribute('aria-current')
        row.setAttribute('aria-current','true')
        selected.replaceChildren(inspect(r))
      }
      for (const [column,value] of cells(r).entries()) {
        const cell=row.insertCell()
        if (column===0 && inspect) {
          const link = button('',select)
          link.append(value??'—')
          cell.append(link)
        } else cell.append(value??'—')
      }
      if (inspect) {
        row.onclick=e => {
          if (!e.target.closest('button') && window.getSelection().isCollapsed) select()
        }
        if (offset+i===index) select()
      }
    }
  }
  go(initial)
  return block
}

function tabs(items) {
  const bar = node('div',null,'dataTabs')
  const pane = node('div')
  const select = i => {
    tab=i
    for (const [n,item] of [...bar.children].entries()) item.setAttribute('aria-pressed',n===i)
    pane.replaceChildren(items[i][1]())
  }
  items.forEach(([name],index) => bar.append(button(name,() => select(index))))
  el('dataset').append(bar,pane)
  select(items[tab] ? tab : 0)
}

function heading(text, caption) {
  el('viewDescription').textContent = text
  el('dataState').textContent = caption || ''
}

function assignments(runs) {
  return grid({
    title:'执行分配',headers:['Run ID','类型','状态','执行实例','开始时间'], rows:runs,
    cells:r=>[brief(r.run_id),r.kind,runStatus(r),podName(r),clock(r.started_at)],
    inspect:r=>details('执行分配',{'Run ID':r.run_id,'Worker ID':r.worker_id || '尚未分配',
      '宿主 Run ID':r.host_run_id===r.run_id?null:r.host_run_id,'提交时间':date(r.created_at)})
  })
}

function pods(data) {
  const runs=[...data.runs].reverse()
  if (!data.pods) {
    heading('本次对话的执行记录','未接入 Kubernetes 清单。这里显示的是数据库里的 Worker ID。')
    el('dataset').append(assignments(runs))
    return
  }
  const {items, sampled_at} = data.pods
  const clusters = new Set(items.map(r=>r.cluster))
  const matches = r => runs.filter(a=>podName(a)===r.pod)
  const stale = Math.abs(Date.parse(data.sampled_at)-Date.parse(sampled_at))>60000
  const latest = items.findIndex(r=>r.pod===podName(runs.find(a=>a.worker_id) || {}))
  heading(clusters.size+' 个集群 · '+items.filter(r=>r.ready).length+' / '+items.length+
    ' 个 Pod 就绪 · 采样于 '+date(sampled_at),stale
    ? '清单已超过 1 分钟。请在部署端重新采样，再刷新此页。'
    : '按 Worker ID 的主机名匹配本次对话。执行分配中保留已下线实例的记录。')
  tabs([
    ['Pod 列表',()=>grid({
      title:'项目 Worker', headers:['Pod 名称','集群','运行阶段','就绪','重启次数','本次对话'],
      rows:items, initial:Math.max(0,latest), empty:'当前采样未找到匹配的 Worker Pod。',
      cells:r=>[r.pod,r.cluster,status(r.phase,r.phase==='Running',r.phase==='Failed'),
        r.ready?'Ready':'未就绪',r.restarts,matches(r).length ? matches(r).length+' 次运行':'—'],
      inspect:r=>details('Pod 详情',{
        '命名空间':r.namespace,'节点':r.node || '待调度','启动时间':date(r.started_at),
        '关联的 Run ID':matches(r)[0]?.run_id || '未执行本次对话',
        ...Object.fromEntries(matches(r).slice(1,5).map((a,i)=>['更早的运行 '+(i+1),a.run_id]))
      })
    })],
    ['执行分配',()=>assignments(runs)]
  ])
}

function sql(data) {
  const {session:s, events, runs} = data
  heading('当前会话 · '+runs.length+' 条运行记录 · '+count(s.cursor)+' 条事件',
    '事件表最多显示最近 512 条。未上报的 Token 用量显示为「—」。')
  tabs([
    ['ia_runs',()=>grid({
      title:'ia_runs',headers:['Run ID','类型','状态','输入 Token','输出 Token','提交时间'],
      rows:[...runs].reverse(), cells:r=>[brief(r.run_id),r.kind,runStatus(r),
        count(r.input_tokens),count(r.output_tokens),clock(r.created_at)],
      inspect:r=>details('运行详情',{'Run ID':r.run_id,'Worker ID':r.worker_id || '尚未分配',
        'Session ID':s.id,'开始时间':date(r.started_at),'宿主 Run ID':r.host_run_id===r.run_id?null:r.host_run_id,'优先级':r.priority})
    })],
    ['ia_chats',()=>grid({
      title:'ia_chats',headers:['Session ID','会话标题','事件游标','版本','更新时间'], rows:[s],
      cells:r=>[brief(r.id),node('span',r.title,'dataTitle'),r.cursor,r.version,date(r.updated_at)],
      inspect:r=>details('会话详情',{'Session ID':r.id,'活动 Run ID':r.active_run_id || '无',
        '已暂停':r.paused?'是':'否','正在停止':r.stopping?'是':'否'})
    })],
    ['ia_events',()=>grid({
      title:'ia_events',headers:['序号','事件类型','Run ID','归属实例','待导出','发生时间'],
      rows:events,filter:r=>r.kind!=='delta',
      cells:r=>['#'+r.seq,r.kind,brief(r.run_id),podName(r),r.export_pending?'是':'否',clock(r.created_at)],
      inspect:r=>details('事件详情',{'Event ID':s.id+':'+r.seq,'Run ID':r.run_id,
        'Worker ID':r.worker_id,'宿主 Run ID':r.host_run_id===r.run_id?null:r.host_run_id})
    })]
  ])
}

function sourceNote(v) {
  const stale = Math.abs(Date.parse(v.captured_at)-Date.now())>60000
  return '独立只读采样于 '+date(v.captured_at)+(stale ? '，已超过 1 分钟，请在部署端重新采样。':'。')
}

function redis(data) {
  if (data.external_sample && !data.redis) return heading('此会话暂无 Redis 采样。','请在部署端采集当前会话的唤醒键，再刷新本页。')
  if (data.redis?.captured_at) {
    const {keys} = data.redis
    heading('唤醒列表 · '+keys.length+' 个相关键', sourceNote(data.redis)+'公共列表只发送唤醒信号，长度为零时仍可能有任务执行。')
    el('dataset').append(grid({
      title:'Redis 唤醒键', headers:['键名','采样时长度','剩余有效期','键状态'],rows:keys,
      cells:r=>[r.key,r.length,r.ttl===-2?'—':r.ttl===-1?'永久':r.ttl+' 秒',
        r.ttl===-2?'不存在':status('存在',true)],
      inspect:r=>details('键详情',{'唤醒对象':r.pending?'工作区的空闲 Worker':'项目的指定 Worker',
        'TTL 返回值':r.ttl,'数据来源':'Redis · LLEN / TTL','采样时间':date(data.redis.captured_at)})
    }))
    return
  }
  if (!data.redis) return heading('未连接 Redis。','配置 IA_REDIS_URL 后即可查看唤醒列表和写入回执。')
  const {keys,commands,receipts} = data.redis
  heading('本次对话保留 '+receipts.length+' 条写入回执 · '+keys.length+' 个相关键',
    '回执来自当前 API 进程最近 256 次成功写入。键可被消费或过期，实例统计包含其他对话。')
  tabs([
    ['写入回执',()=>grid({
      title:'Redis 写入回执',headers:['Run ID','命令','目标键','写入时长度','回执时间'],rows:receipts,
      empty:'当前 API 进程没有保留此会话的写入回执，仍可查看相关键。',
      cells:r=>[brief(r.run_id),status('RPUSH',true),r.key,r.length,clock(r.at)],
      inspect:r=>details('写入详情',{'Run ID':r.run_id,'目标键':r.key,
        '当前长度（LLEN）':keys.find(k=>k.key===r.key)?.length??'未采样','回执时间':date(r.at)})
    })],
    ['相关键',()=>grid({
      title:'Redis 相关键',headers:['Key','当前长度','剩余有效期','键状态'],rows:keys,
      cells:r=>[r.key,r.length,r.ttl===-2?'—':r.ttl===-1?'永久':r.ttl+' 秒',
        r.ttl===-2?'不存在':status('存在',true)],
      inspect:r=>details('键详情',{'唤醒对象':r.pending?'任一空闲 Worker':'指定 Worker',
        'TTL 返回值':r.ttl,'本次对话的写入回执':receipts.filter(a=>a.key===r.key).length})
    })],
    ['实例统计',()=>grid({
      title:'Redis 实例统计',headers:['命令','用途','实例累计调用次数'],rows:commands,
      cells:r=>[r.command,({RPUSH:'发送唤醒',BLPOP:'等待并取出消息',LTRIM:'限制列表长度',EXPIRE:'设置过期时间'})[r.command],count(r.calls)]
    })]
  ])
}

function kafka(data) {
  if (data.external_sample && !data.kafka) return heading('此会话暂无 Kafka 采样。','请在部署端采集当前会话的消息元数据，再刷新本页。')
  if (!data.kafka) return heading('未连接 Kafka。','配置 IA_KAFKA_BOOTSTRAP 后即可查询主题和分区。')
  const {topic,partitions,messages} = data.kafka
  const total = new Set(messages.map(m=>m.seq)).size
  const partial = partitions.some(p=>!p.complete)
  heading('主题 '+topic+' · '+partitions.length+' 个分区 · 窗口内 '+total+' 条唯一事件 · 待导出 '+data.export_pending+' 条',
    (data.kafka.captured_at?sourceNote(data.kafka):'')+(partial?'部分分区未读完。':'')+'按会话序号排序。仅查询各分区末尾的有限窗口，不提交消费位点。')
  tabs([
    ['会话事件',()=>grid({
      title:'Kafka 事件',headers:['序号','事件类型','Run ID','分区','Offset','写入时间'],
      rows:messages,filter:r=>r.kind!=='delta',empty:'最近的读取窗口内暂无本会话的事件，可稍后刷新。',
      cells:r=>['#'+r.seq,r.kind,brief(r.run_id),r.partition,r.offset,clock(r.timestamp_ms)],
      inspect:r=>details('消息详情',{'Event ID':data.session.id+':'+r.seq,'Run ID':r.run_id,
        '消息键校验':r.key_matches?(r.key_scope==='session'?'匹配 Session ID':'匹配 Run ID'):'不匹配',
        '宿主 Run ID':r.host_run_id===r.run_id?null:r.host_run_id})
    })],
    ['分区与位点',()=>grid({
      title:'Kafka 分区',headers:['分区','最早位点','读取起点','末尾位点（不含）','窗口读取'],
      rows:partitions,cells:p=>[p.partition,p.beginning,p.start,p.end,status(p.complete?'完成':'部分',p.complete,!p.complete)],
      inspect:p=>details('分区详情',{'主题':topic,'此窗口内匹配消息':messages.filter(r=>r.partition===p.partition).length})
    })]
  ])
}

const views = {pods,sql,redis,kafka}
async function load(key,refresh=false) {
  const epoch=++version
  const name={pods:'执行实例',sql:dbName(),redis:'Redis',kafka:'Kafka'}[key]
  view=key
  if (!refresh) tab=0
  for (const l of links) {
    if (l.dataset.source===key) l.setAttribute('aria-current','page')
    else l.removeAttribute('aria-current')
  }
  el('viewName').textContent=name
  document.title=name+' · Interactive Agent'
  if (!refresh) {
    el('dataset').replaceChildren()
    el('viewDescription').textContent=''
    el('inspectionScroll').scrollTop=0
    el('viewName').focus({preventScroll:true})
  }
  el('dataState').textContent='正在读取…'
  el('dataStamp').textContent=''
  el('reloadData').disabled=true
  el('dataset').setAttribute('aria-busy','true')
  try {
    const data=await request('/sessions/'+encodeURIComponent(scope.sid)+'/inspect/'+key)
    if (!scope || epoch!==version) return
    el('dataset').replaceChildren()
    el('dataStamp').textContent='读取于 '+clock(data.sampled_at)
    if (key==='pods' && data.pods) el('viewName').textContent='Kubernetes Pods'
    views[key](data)
  } catch (e) {
    if (!scope || epoch!==version) return
    el('dataset').replaceChildren()
    el('viewDescription').textContent='读取失败'
    el('dataState').textContent=e.message
  } finally {
    if (epoch===version) {
      el('reloadData').disabled=false
      el('dataset').removeAttribute('aria-busy')
    }
  }
}

export function openInspector(sid,title,config) {
  scope={sid,config,title:document.title}
  el('scopeName').textContent=title
  el('inspector').hidden=false
  el('shell').inert=true
  document.querySelector('[data-source=sql] span').textContent=dbName()
  load(document.querySelector('[data-source=pods]').hidden?'sql':'pods')
}
export function closeInspector() {
  if (!scope) return
  ++version
  el('inspector').hidden=true
  el('shell').inert=false
  el('dataset').replaceChildren()
  document.title=scope.title
  scope=null
  el('inspect').focus({preventScroll:true})
}

el('back').onclick=closeInspector
el('reloadData').onclick=()=>load(view,true)
for (const link of links) link.onclick=()=>load(link.dataset.source)
document.addEventListener('keydown',e=>{
  if (e.key==='Escape' && scope && !el('modal').open) {
    e.stopImmediatePropagation()
    closeInspector()
  }
})
