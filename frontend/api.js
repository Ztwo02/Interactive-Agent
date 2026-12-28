// Discard the tab credential stored by earlier releases on the next page load.
try { sessionStorage.removeItem('ia_access') } catch { /* storage may be disabled */ }

export const workspace = {platform:false, csrf:'', user:null, project:null, projects:[], readOnly:false}
export const scopedKey = key => workspace.platform && workspace.project ?
  ['ia',workspace.user.id,workspace.project.id,key].join(':') : 'ia_'+key

function endpoint(path) {
  if (path==='/entry' || path.startsWith('/v2/')) return '/api'+path
  if (workspace.platform && !workspace.project) throw new Error('请选择一个项目')
  return workspace.platform ? '/api/v2/projects/'+encodeURIComponent(workspace.project.id)+path : '/api'+path
}

export async function request(path, method='GET', data, key) {
  if (workspace.readOnly && method!=='GET' && !['/v2/auth/login','/v2/auth/logout'].includes(path)) {
    throw new Error('恢复核查中，只能查看已有数据。')
  }
  const h = {}
  const upload = data instanceof FormData
  if (data !== undefined && !upload) h['Content-Type'] = 'application/json'
  if (workspace.csrf && method!=='GET') h['X-IA-CSRF'] = workspace.csrf
  if (key) h['Idempotency-Key'] = key
  let res
  try {
    res = await fetch(endpoint(path),{
      method,body:upload?data:JSON.stringify(data),headers:h,cache:'no-store',signal:AbortSignal.timeout(upload?90000:15000)
    })
  } catch {
    throw new Error('无法连接服务，请检查网络后重试')
  }
  const value = res.status === 204 ? null : await res.json().catch(() => null)
  if (!res.ok) {
    const detail = typeof value?.detail === 'string' ? value.detail : ''
    if (workspace.platform && workspace.user && res.status===401) document.dispatchEvent(new Event('ia-logout'))
    const error = new Error(res.status === 401 && !workspace.platform ? '服务拒绝访问，请检查服务端或代理的访问设置' :
      res.status === 409 ? (detail || '状态已改变，已重新读取对话') :
      detail || '请求未完成 (' + res.status + ')')
    error.status = res.status
    throw error
  }
  if (!value && res.status !== 204) throw new Error('未收到完整的返回内容')
  return value
}

// Reconnect from the last snapshot cursor, even when a proxy closes the stream.
export async function stream(path, signal, changed, connected) {
  const res = await fetch(endpoint(path),{signal,cache:'no-store'})
  if (workspace.platform && (res.status===401 || res.status===404)) document.dispatchEvent(new Event('ia-logout'))
  if (!res.ok || !res.body) throw new Error('事件流暂不可用')
  const reader = res.body.pipeThrough(new TextDecoderStream()).getReader()
  connected()
  let pending = ''
  while (!signal.aborted) {
    const chunk = await reader.read()
    if (chunk.done) break
    pending += chunk.value
    const lines = pending.split(/\r?\n/)
    pending = lines.pop()
    for (const line of lines) {
      if (line==='event: revoked') {
        document.dispatchEvent(new Event('ia-logout'))
        return
      }
      if (line.startsWith('data:')) changed()
    }
  }
}
