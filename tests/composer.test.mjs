import test from 'node:test'
import assert from 'node:assert/strict'
import {randomUUID} from 'node:crypto'

const storage = new Map()
Object.defineProperty(globalThis, 'sessionStorage', {value:{
  getItem:key=>storage.get(key) ?? null,
  setItem:(key,value)=>storage.set(key,value),
  removeItem:key=>storage.delete(key)
}})
const {workspace, scopedKey} = await import('../frontend/api.js')
const {draftKeyAction, pendingPosts, sourcesFor} = await import('../frontend/composer.js')
const project = (uid='owner',pid='orders') => Object.assign(workspace,{
  user:{id:uid},project:{id:pid},platform:true,readOnly:false
})

test('candidate confirmation, line breaks and repeated keys do not send',()=>{
  const key=options=>({key:'Enter',preventDefault(){this.prevented=true},...options})
  for (const options of [{isComposing:true},{keyCode:229,metaKey:true},{shiftKey:true},{key:'a'}]) {
    const e=key(options)
    assert.equal(draftKeyAction(e,true),undefined)
    assert.equal(e.prevented,undefined)
  }
  const held=key({repeat:true})
  assert.equal(draftKeyAction(held,true),undefined)
  assert.equal(held.prevented,true)
  for (const k of ['ctrlKey','metaKey']) {
    assert.equal(draftKeyAction(key({[k]:true}),true),'guide')
    assert.equal(draftKeyAction(key({[k]:true}),false),'send')
  }
  assert.equal(draftKeyAction(key(),true),'send')
})

test('reload preserves the original key and body without auto-sending or crossing projects',()=>{
  const sid=randomUUID()
  const header={target_run_id:randomUUID(),priority:'next'}
  for (const [path,data] of [['/messages',{text:'现状'}],['/guidance',{...header,text:'请精简'}],
      ['/guidance',{...header,run_id:randomUUID(),version:15}]]) {
    project()
    const input={path,data,sid,key:randomUUID()}
    const pending=pendingPosts()
    pending.save(input)
    assert.equal(pending.has(sid),false)
    pending.uncertain(input)
    assert.deepEqual(pending.get(sid),input)
    for (const identity of [['owner','stock'],['reviewer','orders']]) {
      project(...identity)
      const other=pendingPosts()
      other.restore(sid)
      assert.equal(other.has(sid),false)
    }
    project()
    workspace.readOnly=true
    const frozen=pendingPosts()
    frozen.restore(sid)
    assert.equal(frozen.has(sid),false)
    project()
    const again=pendingPosts()
    again.restore(sid)
    assert.deepEqual(again.get(sid),input)
    again.delete(sid)
    assert.equal(storage.size,0)
  }
})

test('forged routes, keys and stale contents never become retry buttons',()=>{
  project()
  const sid=randomUUID()
  const input={key:randomUUID(),sid,path:'/messages',data:{text:'example'}}
  const key=scopedKey('pending-'+sid)
  const check=()=>{
    const pending=pendingPosts()
    pending.restore(sid)
    assert.equal(pending.has(sid),false)
  }
  for (const change of [{sid:randomUUID()}, {path:'/changes'}, {key:'wrong'}, {data:{}},
      {path:'/guidance'}, {data:{text:'test',url:'bad'}}]) {
    storage.set(key,JSON.stringify({...input,...change}))
    check()
  }
  storage.set(key,'{')
  check()
  storage.clear()
  workspace.platform=false
  pendingPosts().save(input)
  assert.equal(storage.size,0)
})

test('issue citations before observation details, even when inspection ran first',()=>{
  const tools=[
    {evidence:{observation:{target:'test'}}},
    {evidence:{references:['a','b'],mode:'关键词',locators:{a:{title:'手册',heading:'副本调整',location:'第 5 行'}}}},
    {evidence:null},
    {evidence:{references:['b','c'],mode:'关键词'}}
  ]
  const result=sourcesFor(tools)
  assert.deepEqual(result.references.map(x=>x.id),['a','b','c'])
  assert.deepEqual(result.modes,['关键词'])
  assert.deepEqual(result.references[0],{id:'a',short:'副本调整',title:'手册 · 副本调整 · 第 5 行'})
  assert.equal(result.references[1].short,undefined)
})
