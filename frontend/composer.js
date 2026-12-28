// State is scoped to the signed-in user, project and tab. Nothing here triggers a send.
import {workspace, scopedKey} from './api.js'

export function draftKeyAction(e, active) {
  if (e.key!=='Enter' || e.isComposing || e.keyCode===229 || e.shiftKey) return
  e.preventDefault()
  if (e.repeat) return
  return (e.metaKey || e.ctrlKey) && active ? 'guide' : 'send'
}

// An unacknowledged POST must keep its original idempotency key across reloads.
// Accept only composer routes, never a URL, headers or a verb taken from storage.
const identifier = value => typeof value==='string' && /^[0-9a-f-]{32,36}$/.test(value)
function valid(intent,sid) {
  if (!intent || intent.sid!==sid || !identifier(sid) || !identifier(intent.key)) return false
  const d=intent.data
  if (!d || typeof d!=='object' || Array.isArray(d)) return false
  const text=typeof d.text==='string' && d.text.trim()!=='' && d.text.length<=16000
  if (intent.path==='/messages') return text && Object.keys(d).length===1
  if (intent.path!=='/guidance' || !identifier(d.target_run_id) || !['now','next'].includes(d.priority)) return false
  if (text) return Object.keys(d).length===3
  return identifier(d.run_id) && Number.isSafeInteger(d.version) && d.version>=0 && Object.keys(d).length===4
}

export function pendingPosts() {
  const items=new Map()
  const storageKey=sid => scopedKey('pending-'+sid)
  const enabled=()=>workspace.platform && workspace.user && workspace.project && !workspace.readOnly
  return {
    get(sid) { return items.get(sid) },
    has(sid) { return items.has(sid) },
    restore(sid) {
      if (!enabled() || !sid || items.has(sid)) return
      try {
        const intent=JSON.parse(sessionStorage.getItem(storageKey(sid)))
        if (valid(intent,sid)) items.set(sid,intent)
      } catch { /* No valid saved request in this tab. */ }
    },
    save(intent) {
      if (!enabled()) return
      try {
        sessionStorage.setItem(storageKey(intent.sid), JSON.stringify(intent))
      } catch { /* In-memory retries still work without storage. */ }
    },
    uncertain(intent) {
      items.set(intent.sid,intent)
    },
    delete(sid) {
      items.delete(sid)
      if (enabled()) {
        try { sessionStorage.removeItem(storageKey(sid)) } catch { /* Storage disabled. */ }
      }
    }
  }
}

export function sourcesFor(tools) {
  const references=new Map(), modes=new Set()
  for (const {evidence} of tools) {
    for (const id of evidence?.references || []) {
      const label=evidence.locators?.[id] || {}
      const short=label.heading || label.location || label.title
      const title=[label.title,label.heading,label.location].filter(Boolean).join(' · ')
      if (!references.has(id)) references.set(id,{id,short,title})
    }
    if (evidence?.mode) modes.add(evidence.mode)
  }
  return {references:[...references.values()], modes:[...modes]}
}
