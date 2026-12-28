import {request,workspace as w} from './api.js'
import {node,el,button,notice,ask,info,icon} from './ui.js'
import {register,role,field,form,pane,check,disclosure,row,timestamp,reloadSection,showSection,uuid} from './project.js'

const K='/knowledge'
const names={published:'已发布',revoked:'已停用',pending:'等待导入',unchanged:'版本未变',processing:'处理中',
  waiting:'等待处理',failed:'导入失败',unavailable:'暂时无法同步',empty:'目录为空',expired:'需重新核对公开来源'}
const short=value=>value?.slice(0,10)||'尚无版本'
const keyFor=()=>{
  let last, key
  return value=>{
    const id=JSON.stringify(value)
    if (id!==last) { last=id; key=uuid() }
    return key
  }
}

export async function openSource(id) {
  try {
    const s=await request('/citations/'+encodeURIComponent(id))
    const content=node('div',null,'quoteBody')
    const loc=[s.heading,s.location].filter(Boolean).join(' · ')
    if(s.updated) content.append(node('p','这是回答当时引用的版本，项目中已有新版。','warn'))
    content.append(node('p',loc,'subtle'),node('blockquote',s.text))
    if(s.version==='sample-v1') content.append(node('p','入门示例','subtle'))
    else content.append(disclosure('核对版本和原件',info({
      '公开仓库':s.repository,'文档版本':s.version,'发布时间':timestamp(s.created_at),'原件 SHA-256':s.digest
    })))
    content.dataset.reference=id
    ask({title:s.title,content,submit:'返回'})
    const dialog=el('modal')
    const check=async()=>{
      if(!dialog.open||!content.isConnected) { clearInterval(interval); return }
      try { await request('/citations/'+encodeURIComponent(id)) }
      catch {
        content.replaceChildren(node('p','无法核对来源权限，请稍后重新打开。','warn'))
        clearInterval(interval)
      }
    }
    const interval=setInterval(check,4500)
    dialog.addEventListener('close',()=>{ clearInterval(interval);content.remove() },{once:true})
  } catch(err) { notice(err.message) }
}

function upload(source) {
  const git=source?.kind==='git'
  const label=git?'选择已核对的 ZIP 快照':source?'选择同格式的新版文件':'选择 PDF、DOCX 或 Markdown'
  const fields=[field(label,'file','',{type:'file',accept:git?'.zip':'.md,.docx,.pdf'})]
  if(!source) fields.push(check('先仅自己可读','private',true))
  const id=keyFor()
  return form(fields,git?'导入快照':'上传并解析',async(data,body)=>{
    const file=data.file
    if(!file.size || file.size>30*1024*1024) throw new Error('请选择 30 MB 以内的非空文件')
    if(source) {
      body.set('source_id',source.id)
      body.set('version',source.version)
    }
    const task=await request(K+'/files','POST',body,id([file.name,file.size,file.lastModified,data.private]))
    notice('文件已接收，解析完成后会自动更新')
    await showSection('knowledge',{focus:task.source_id})
  })
}

function reading(doc) {
  return showSection('knowledge',{doc})
}

async function documentView(view,doc,isCurrent) {
  const header=row(doc.path,short(doc.version)+' · '+doc.sections+' 个片段',
    button('全部资料',()=>showSection('knowledge')))
  view.append(header)
  let start=0
  const list=node('div',null,'libraryText')
  const more=button('继续阅读',()=>load().catch(e=>notice(e.message)))
  const load=async()=>{
    more.disabled=true
    try {
      const result=await request(K+'/documents/'+doc.id+'?start='+start)
      if(!isCurrent()) return
      if(result.items.some(item=>item.version!==doc.version)) {
        await showSection('knowledge')
        notice('文件已更新，请重新选择版本')
        return
      }
      for(const item of result.items) {
        const excerpt=node('section')
        const title=[item.heading,item.location].filter(Boolean).join(' · ')
        excerpt.append(button(title,()=>openSource(item.reference)),node('p',item.text))
        list.append(excerpt)
      }
      start+=result.items.length
      more.hidden=start>=result.total
    } finally { more.disabled=false }
  }
  view.append(list,more)
  await load()
  const timer=setInterval(async()=>{
    try {
      const result=await request(K+'/documents/'+doc.id+'?start=0&size=1')
      if(result.items[0]?.version===doc.version) return
    } catch { /* drop stale text on loss of access */ }
    if(isCurrent()) {
      list.replaceChildren(node('p','内容或权限已变更，请返回全部资料。','subtle'))
      more.hidden=true
    }
    clearInterval(timer)
  },5000)
  return ()=>clearInterval(timer)
}

function adminSource(s, people, isolated) {
  const details=disclosure('管理来源')
  const sharing=form([
    check('全体项目成员','all',s.members.includes('*')),
    ...people.filter(m=>m.active && m.roles.includes('member')).map(m=>check(m.name,'members',s.members.includes(m.id),m.id))
  ],'保存阅读权限',async(data,body)=>{
    const members=data.all?['*']:body.getAll('members')
    await request(K+'/bases/'+s.id+'/grants','PUT',{version:s.version,members})
    notice('已更新阅读权限')
    await reloadSection()
  })
  const all=sharing.querySelector('[name=all]')
  all.onchange=()=>sharing.querySelectorAll('[name=members]').forEach(input=>{input.disabled=all.checked})
  all.onchange()
  if(s.kind==='git') {
    details.append(node('p',s.repository+' · '+s.branch+' / '+s.directory,'mono'))
    if(!isolated) {
      const id=uuid()
      details.append(button('同步公开目录',async e=>{
        const b=e.currentTarget
        b.disabled=true
        try {
          await request(K+'/sources/'+s.id+'/sync','POST',{version:s.version},id)
          await reloadSection()
        } catch(err) { notice(err.message) }
        finally { b.disabled=false }
      }))
    } else details.append(node('p','当前环境不联网。请先核对原始公开仓库、提交和清单，再导入快照。','subtle'))
  }
  details.append(upload(s),node('h4','谁可以阅读'),sharing,button('停用来源',()=>ask({
    title:'停用这份资料？',content:node('p','此前的引用将无法打开，使用过这份资料的回答将被隐藏。如需重新启用，请重新导入。'),
    submit:'确认停用',action:async()=>{
      await request(K+'/sources/'+s.id,'PATCH',{enabled:false,version:s.version})
      await reloadSection()
    }
  })))
  return details
}

function searchView() {
  const match=node('div')
  match.setAttribute('aria-live','polite')
  const search=form([field('在当前项目查原文','query','',{placeholder:'输入关键词、服务或错误码',type:'search',maxLength:512})],
    '查找',async data=>{
      match.replaceChildren()
      const result=await request(K+'/search','POST',data)
      if(result.warning) match.append(node('p',result.warning,'warn'))
      for(const item of result.sources) match.append(row(item.title+' · '+item.location,
        item.text.slice(0,110),button('打开原文',()=>openSource(item.reference))))
    })
  const wrap=node('div')
  search.classList.add('findMaterial')
  wrap.append(search,match)
  return wrap
}

async function preferences(view,isCurrent) {
  const list=await request('/memories')
  if(!isCurrent()) return
  const box=pane('我的回答偏好','仅用于本人在当前项目的新任务。未保存的内容不会加入长期偏好。')
  const labels={length:'回答长短',format:'组织方式',language:'回答语言'}
  for(const [key, label] of Object.entries(labels)) {
    const m=list.items.find(x=>x.name===key)
    const editor=form([
      field(label,'value',m?.value,{tag:'select',choices:Object.entries(list.choices[key])}),
      field('有效天数','days',90,{type:'number',min:1,max:365})
    ],m?'更新偏好':'保存偏好',async data=>{
      const body={name:key,value:data.value,days:Number(data.days)}
      if(m) body.version=m.version
      await request('/memories'+(m?'/'+m.id:''),m?'PATCH':'POST',body)
      notice('已保存回答偏好')
      await reloadSection()
    })
    const items=[editor]
    if(m) items.unshift(row(m.label, '到期时间 '+timestamp(m.expires_at),
      button('删除偏好',async()=>{
        try {
          await request('/memories/'+m.id+'?version='+m.version,'DELETE')
          notice('偏好已删除')
          await reloadSection()
        } catch(e) { notice(e.message) }
      })))
    box.append(disclosure(label+' · '+(m?.label||'跟随对话'),...items))
  }
  view.append(box)
}

register('knowledge','项目资料','books',async(view,args,isCurrent)=>{
  if(args.doc) return documentView(view,args.doc,isCurrent)
  const data=await request(K+'/sources')
  const admin=role('admin')&&!w.readOnly
  const people=admin?(await request('/members')).items:[]
  if(!isCurrent()) return
  if(role('member')&&!w.readOnly) view.append(searchView())
  if(admin) {
    const id=keyFor()
    const repo=form([
      field('来源名称','name','',{placeholder:'例如部署手册',maxLength:80}),
      field('公开仓库','repository','',{placeholder:'用户名/仓库名'}),
      field('分支','branch','main'),field('目录','directory','docs')
    ],'登记来源',async body=>{
      const s=await request(K+'/sources','POST',body,id(body))
      await showSection('knowledge',{focus:s.id})
    })
    const add=node('div',null,'libraryAdd')
    add.append(disclosure('上传文件',node('p','单个文件最大 30 MB。扫描件需要先识别文字。','subtle'),upload()),
      disclosure('添加公开 Git 目录',node('p',data.isolated?
        '隔离部署不访问外网。登记后可从管理来源导入经审核的快照。':
        '仅同步已登记的公开目录，需要独立的同步进程。','subtle'),repo))
    view.append(add)
  }
  const library=pane('已添加的资料')
  const archived=disclosure('已停用的来源')
  let count=0, pending=false
  for(const s of data.items) {
    if(!s.enabled) { archived.append(row(s.name,'已停用')); continue }
    count++
    const entry=node('div',null,'librarySource')
    const waiting=['waiting','processing'].includes(s.job?.status)
    if(waiting) pending=true
    const status=names[waiting?s.job.status:s.status]||s.status
    const items=[status]
    if(s.checked_at) items.push(timestamp(s.checked_at))
    if(s.revision) items.push(short(s.revision))
    if(s.kind==='file'&&s.documents[0]) {
      const d=s.documents[0]
      items.push(d.sections+' 个片段',d.embedding?'向量和关键词':'仅关键词')
    }
    const action=s.kind==='file'&&s.documents[0]?button('阅读',()=>reading(s.documents[0])):null
    entry.append(row(s.name,items.join(' · '),action))
    if(s.job?.error) entry.append(node('p',s.job.error+(s.documents.length?' 仍可阅读上次成功发布的版本。':''),'warn'))
    if(s.kind==='git'&&s.documents.length) {
      const docs=disclosure('浏览 '+s.documents.length+' 份文档')
      for(const d of s.documents) docs.append(row(d.path,short(d.version)+' · '+d.sections+' 个片段',button('阅读',()=>reading(d))))
      entry.append(docs)
    }
    if(admin && !waiting) {
      const detail=adminSource(s,people,data.isolated)
      if(args.focus===s.id && s.kind==='git' && !s.revision) detail.open=true
      entry.append(detail)
    }
    library.append(entry)
  }
  if(!count) library.append(node('p',admin?'可以上传一份手册，让对话回答时带上可核对的出处。':'当前项目还没有可阅读的资料。','subtle'))
  if(archived.children.length>1) library.append(archived)
  view.append(library)
  if(data.samples.length) {
    const examples=pane('入门示例','未导入资料时可以先用这两份示例提问。')
    for(const item of data.samples) examples.append(row(item.title,item.location,button('打开原文',()=>openSource(item.reference))))
    view.append(examples)
  }
  if(role('member')&&!w.readOnly) await preferences(view,isCurrent)
  const stamp=res=>JSON.stringify(res.items.map(x=>[x.id,x.version,x.status,x.readable,x.job?.status]))
  const timer=setInterval(async()=>{
    if(!isCurrent()||document.hidden) return
    try {
      const fresh=await request(K+'/sources')
      if(isCurrent()&&stamp(fresh)!==stamp(data)) await reloadSection()
    } catch(e) {
      if(isCurrent()) view.replaceChildren(node('p',e.message,'warn'),button('重新读取',reloadSection))
    }
  },pending?1800:8000)
  return ()=>clearInterval(timer)
},()=>role('member')||role('admin'))
