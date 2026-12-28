import {request} from './api.js'
import {node,button,ask,notice} from './ui.js'
import {field,form,disclosure,check,pane,reloadSection} from './project.js'

const path='/policies/default'
const ops=[['restart','滚动重启'],['up','扩容'],['down','缩容']]
const modes=[['review','指定审批人'],['deny','禁止'],['self','本人确认重启，仅独占沙箱']]
const label=(pairs,key)=>pairs.find(x=>x[0]===key)?.[1]||key
const select=pairs=>({tag:'select',choices:pairs})
const ruleKey=r=>r.name+' · '+label(ops,r.operation)+' · '+(r.enabled?label(modes,r.mode):'已关闭')

function decisionSteps(rule,approvers) {
  const steps=node('div',null,'editorStages')
  const add=button('添加下一级',()=>stage([]))
  function stage(ids) {
    if(steps.children.length>=4) return
    const group=node('fieldset')
    const legend=node('legend')
    group.append(legend)
    if(!approvers.length) group.append(node('p','请先在账号与项目中添加审批人。','subtle'))
    for(const person of approvers) group.append(check(person.name,'step',ids.includes(person.id),person.id))
    const drop=button('移除此级',()=>{ group.remove(); count() })
    group.append(drop)
    steps.append(group)
    count()
  }
  function count() {
    const total=steps.children.length
    Array.from(steps.children).forEach((box,i)=>{
      box.querySelector('legend').textContent='第 '+(i+1)+' 级 · 任选一人'
      box.querySelector('button').hidden=total===1
    })
    add.hidden=total>=4
  }
  for(const ids of rule?.stages?.length?rule.stages:[[]]) stage(ids)
  const read=()=>Array.from(steps.children,box=>Array.from(box.querySelectorAll('input:checked'),input=>input.value))
  return {steps,add,read}
}

function ruleEditor(rule, index, ctx) {
  const {policy,targets,people}=ctx
  const approvers=people.filter(x=>x.active && x.roles.includes('approver'))
  const members=people.filter(x=>x.active && x.roles.includes('member'))
  const chain=decisionSteps(rule,approvers)
  const mode=field('审批方式','mode',rule?.mode||'review',select(modes))
  const target=field('适用目标','target',rule?.target||targets[0][0],select([...targets,['*','项目全部可写目标']]))
  const op=field('动作','operation',rule?.operation||'restart',select(ops))
  function sync() {
    const visible=mode.querySelector('select').value==='review'
    chain.steps.hidden=!visible
    chain.add.hidden=!visible||chain.steps.children.length>=4
  }
  mode.onchange=sync
  sync()
  const simulation=node('div',null,'ruleTrial')
  const outcome=node('p',null,'subtle')
  outcome.setAttribute('role','status')
  function input(body) {
    return {name:body.name,priority:Number(body.priority),target:body.target,operation:body.operation,
      mode:body.mode,enabled:Boolean(body.enabled),stages:body.mode==='review'?chain.read():[]}
  }
  function revised(body) {
    const rules=[...policy.rules]
    const entry=input(body)
    if(entry.stages.some(names=>!names.length)) throw new Error('每个级次需要至少一名审批人')
    rules.splice(index,1,entry)
    return {...policy,rules}
  }
  const editor=form([
    field('规则名称','name',rule?.name,{maxLength:72,placeholder:'例如订单扩容值班审批'}),
    target,op,mode,field('优先级','priority',rule?.priority??10,{type:'number',min:0,max:1000}),
    check('启用规则','enabled',rule?.enabled??true),chain.steps,chain.add,simulation
  ],rule?'更新规则':'添加规则',async data=>{
    await request(path,'PUT',revised(data))
    notice('已保存，待执行的旧版申请需要重新核对')
    await reloadSection()
  })
  const run=button('试算审批链',async()=>{
    try {
      const data=Object.fromEntries(new FormData(editor))
      const change=data.operation==='restart'?null:Number(data.after)
      if((data.operation==='down' && change>=Number(data.before)) ||
         (data.operation==='up' && change<=Number(data.before))) throw new Error('请按所选动作填写试算前后的副本数')
      const result=await request(path+'/simulate','POST',{
        policy:revised(data),applicant:data.applicant,target:data.target==='*'?data.concrete:data.target,
        before:Number(data.before),action:data.operation==='restart'?'restart':'scale',replicas:change
      })
      const show=uid=>people.find(m=>m.id===uid)?.name||'未知人员'
      outcome.textContent=result.allowed?result.plan.rule+' · '+result.plan.stages.map(stage=>stage.map(show).join(' 或 ')).join('，然后由 ')+' 审批':result.reason
      outcome.className=result.allowed?'subtle':'warn'
    } catch(err) { outcome.textContent=err.message }
  })
  const concrete=field('试算目标','concrete',targets[0][0],select(targets))
  concrete.hidden=target.querySelector('select').value!=='*'
  target.onchange=()=>{concrete.hidden=target.querySelector('select').value!=='*'}
  const after=field('目标副本','after',3,{type:'number',min:1,required:false})
  const applyAction=()=>{
    const key=op.querySelector('select').value
    after.hidden=key==='restart'
    if(key==='down') {editor.elements.before.value='3';editor.elements.after.value='2'}
    if(key==='up') {editor.elements.before.value='2';editor.elements.after.value='3'}
  }
  simulation.append(node('p','试算会结合其他已保存的规则，不会修改服务。','subtle'),
    field('申请人','applicant',members[0]?.id,select(members.map(m=>[m.id,m.name]))),
    concrete,field('现有副本','before',2,{type:'number',min:1,required:false}),after,run,outcome)
  applyAction()
  op.onchange=applyAction
  editor.oninput=()=>{outcome.textContent=''}
  if(rule) editor.append(button('删除规则',()=>ask({
    title:'删除这条审批规则？',content:node('p',rule.name),submit:'删除规则',
    action:async()=>{ await request(path,'PUT',{...policy,rules:policy.rules.filter((_,i)=>index!==i)});await reloadSection() }
  })))
  return disclosure(rule?ruleKey(rule,index):'添加审批规则',editor)
}

export async function settings(view,inventory,people) {
  const targets=inventory.filter(t=>t.writable).map(t=>[t.id,t.id])
  const section=pane('审批策略')
  if(!targets.length) {
    section.append(node('p','没有登记可写测试服务。请核对部署清单。','subtle'))
    view.append(section)
    return
  }
  const policy=await request(path)
  const context={targets,people,policy}
  const rules=node('div')
  rules.append(node('p','禁止规则优先。其余规则取最高优先级，同级冲突会阻止提交。共享服务不能自批。','subtle'))
  if(!policy.rules.length) rules.append(node('p','尚未设置策略，当前不能提交变更。','warn'))
  for(const [index,rule] of policy.rules.entries()) rules.append(ruleEditor(rule,index,context))
  rules.append(ruleEditor(null,policy.rules.length,context))
  rules.append(form([field('提交后有效期（分钟）','minutes',policy.minutes,{type:'number',min:1,max:1440})],
    '保存有效期',async data=>{
      await request(path,'PUT',{...policy,minutes:Number(data.minutes)})
      await reloadSection()
    }))
  section.append(disclosure('规则与试算 · 第 '+policy.version+' 版',rules))
  for(const t of inventory.filter(t=>t.writable)) {
    const bounds=form([field('最少副本','minimum',t.minimum,{type:'number',min:1}),
      field('最多副本','maximum',t.maximum,{type:'number',min:1}),
      check('允许重启','restart',t.actions.includes('restart')),check('允许调整副本','scale',t.actions.includes('scale'))],
      '保存服务范围',async data=>{
        const actions=['restart','scale'].filter(k=>data[k])
        await request('/targets/'+t.id,'PUT',{version:t.version,minimum:Number(data.minimum),
          maximum:Number(data.maximum),actions})
        await reloadSection()
      })
    section.append(disclosure('服务范围 · '+t.id,node('p',t.resource,'mono'),bounds))
  }
  view.append(section)
}
