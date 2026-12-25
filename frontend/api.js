// Discard the tab credential stored by earlier releases on the next page load.
try { sessionStorage.removeItem('ia_access') } catch { /* storage may be disabled */ }

export async function request(path, method='GET', data, key) {
  const h = {}
  if (data !== undefined) h['Content-Type'] = 'application/json'
  if (key) h['Idempotency-Key'] = key
  let res
  try {
    res = await fetch('/api' + path,{
      method,body:JSON.stringify(data),headers:h,cache:'no-store',signal:AbortSignal.timeout(15000)
    })
  } catch {
    throw new Error('无法连接服务，请检查网络后重试')
  }
  const value = res.status === 204 ? null : await res.json().catch(() => null)
  if (!res.ok) {
    const detail = typeof value?.detail === 'string' ? value.detail : ''
    const error = new Error(res.status === 401 ? '服务拒绝访问，请检查服务端或代理的访问设置' :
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
  const res = await fetch('/api' + path,{signal,cache:'no-store'})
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
      if (line.startsWith('data:')) changed()
    }
  }
}
