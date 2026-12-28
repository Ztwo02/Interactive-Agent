// Only our own path definitions reach the SVG parser. Chat data stays in text nodes.
const paths = {
  compose:'M20 12v6a3 3 0 0 1-3 3H6a3 3 0 0 1-3-3V7a3 3 0 0 1 3-3h6m-2 7 8-8a2.12 2.12 0 0 1 3 3l-8 8-4 1 1-4Z',
  chart:'M4 3v17h17M9 15V9m5 6V5m5 10v-4',
  more:'M5 12a.8.8 0 1 1-1.6 0 .8.8 0 1 1 1.6 0m7.8 0a.8.8 0 1 1-1.6 0 .8.8 0 1 1 1.6 0m7.8 0a.8.8 0 1 1-1.6 0 .8.8 0 1 1 1.6 0',
  layers:'m3 7 9-5 9 5-9 5-9-5Zm0 5 9 5 9-5M3 17l9 5 9-5',
  topic:'M6 12h5m5-6h2m-7 6 5-6m-5 6 5 6h2M6 12a2 2 0 1 1-4 0 2 2 0 0 1 4 0Zm16-6a2 2 0 1 1-4 0 2 2 0 1 1 4 0Zm0 12a2 2 0 1 1-4 0 2 2 0 1 1 4 0Z',
  database:'M20 6a8 3.3 0 1 1-16 0 8 3.3 0 1 1 16 0ZM4 6v12a8 3.3 0 0 0 16 0V6M4 12a8 3.3 0 0 0 16 0',
  back:'M20 12H4m6-6-6 6 6 6',
  refresh:'M21 4v6h-6m-12 10v-6h6M4 9a8.6 8.6 0 0 1 14-4l3 5M3 14l3 5a8.6 8.6 0 0 0 14-4',
  lock:'M7 11V8a5 5 0 0 1 10 0v3M5 11h14v10H5zM12 15v2',
  open:'M9 4H6a2 2 0 0 0-2 2v12a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2v-3M13 4h7v7M20 4 10 14',
  forward:'M3 12h16m-7-7 7 7-7 7',
  panel:'M5 3h14a2 2 0 0 1 2 2v14a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2M9 3v18',
  plus:'M12 5v14M5 12h14',
  search:'M17 10a7 7 0 1 1-14 0 7 7 0 0 1 14 0M15 15l6 6',
  chat:'M7 18l-4 3V7a3 3 0 0 1 3-3h12a3 3 0 0 1 3 3v8a3 3 0 0 1-3 3H7Z',
  box:'M3 7l9-5 9 5v10l-9 5-9-5V7Zm0 0 9 5 9-5M12 12v10',
  person:'M16 8a4 4 0 1 1-8 0 4 4 0 0 1 8 0ZM4 21v-1a7 6 0 0 1 7-6h2a7 6 0 0 1 7 6v1',
  books:'M4 4h4v16H4zM9 4h4v16H9zM14 5l4-1 3 15-4 1z',
  approval:'M8 4H5v17h14V4h-3M8 3h8v4H8zM8 14l3 3 5-6',
  right:'m9 6 6 6-6 6',
  chevron:'m6 9 6 6 6-6',
  pen:'m15 5 4 4M4 16 16.5 3.5a3 3 0 0 1 4 4L8 20l-5 1 1-5Z',
  activity:'M2 12h4l4-9 4 18 4-9h4',
  up:'M12 20V4m-7 7 7-7 7 7',
  down:'M12 4v16m-7-7 7 7 7-7',
  queue:'M3 5h18M3 12h14M3 19h8m4-2 3 3 4-5',
  stop:'M5 5h14v14H5Z',
  cpu:'M5 5h14v14H5ZM9 2v3m6-3v3m-6 14v3m6-3v3M2 9h3m-3 6h3m14-6h3m-3 6h3M9 9h6v6H9Z',
  guide:'m3 10 18-7-7 18-3-8-8-3Zm8 3L21 3',
  check:'m4 13 5 5L20 6',
  calendar:'M4 5h16v16H4ZM8 3v4m8-4v4M4 10h16M8 15h3',
  file:'M5 3h9l5 5v13H5V3Zm9 0v5h5M9 12h6m-6 4h5',
  code:'m7 7-5 5 5 5m10-10 5 5-5 5M14 4l-4 16',
  close:'m6 6 12 12M18 6 6 18',
  trash:'M3 6h18M9 6V3h6v3M6 6l1 15h10l1-15m-8 4v7m4-7v7',
  copy:'M8 8h12v13H8ZM4 16V3h12',
}
export const el = id => document.getElementById(id)
export function node(tag, text, cls) {
  const n = document.createElement(tag)
  if (text != null) n.textContent = text
  if (cls) n.className = cls
  return n
}
export function icon(name) {
  const svg = document.createElementNS('http://www.w3.org/2000/svg','svg')
  for (const [attr,value] of Object.entries({viewBox:'0 0 24 24',fill:'none',stroke:'currentColor',
    'stroke-width':1.8,'stroke-linecap':'round','stroke-linejoin':'round','aria-hidden':'true'})) svg.setAttribute(attr,value)
  const path = document.createElementNS(svg.namespaceURI,'path')
  path.setAttribute('d',paths[name])
  svg.append(path)
  return svg
}
export function button(label, onClick, symbol) {
  const b = node('button', symbol ? '' : label, symbol ? 'icon' : 'link')
  b.type = 'button'
  if (symbol) {
    b.title = label
    b.setAttribute('aria-label', label)
    b.append(icon(symbol))
  }
  b.onclick = onClick
  return b
}
for (const n of document.querySelectorAll('[data-icon]')) {
  n.append(icon(n.dataset.icon))
  if (n.title) n.setAttribute('aria-label', n.title)
}

let timer
export function notice(message, ms=3600) {
  clearTimeout(timer)
  el('notice').textContent = message
  el('notice').hidden = false
  timer = setTimeout(() => { el('notice').hidden = true },ms)
}

export function ask({title, content, field, submit='确定', action}) {
  const modal = el('modal')
  const form = modal.querySelector('form')
  el('modalTitle').textContent = title
  el('modalBody').replaceChildren(...[content,field].filter(Boolean))
  el('confirm').textContent = submit
  el('confirm').disabled = false
  el('cancel').hidden = !action
  el('cancel').onclick = () => modal.close()
  el('error').textContent = ''
  modal.oncancel = e => { if (el('confirm').disabled) e.preventDefault() }
  form.onsubmit = async e => {
    e.preventDefault()
    if (el('confirm').disabled) return
    const value = field?.value.trim()
    if (field && !value) {
      el('error').textContent = '请填写内容'
      return
    }
    el('confirm').disabled = true
    el('cancel').disabled = true
    try {
      if (action) await action(value)
      modal.close()
    } catch (err) {
      el('error').textContent = err.message
    } finally {
      el('confirm').disabled = false
      el('cancel').disabled = false
    }
  }
  if (!modal.open) modal.showModal()
  if (field) {
    field.setAttribute('aria-label',title)
    field.focus()
    field.select()
  }
}
export function info(entries) {
  const dl = node('dl')
  for (const [key, value] of Object.entries(entries)) {
    if (value !== null && value !== undefined) dl.append(node('dt', key),node('dd', value))
  }
  return dl
}

// A small Markdown subset. All response content stays in text nodes, including raw HTML.
function inline(parent, text) {
  for (const [n, word] of text.split(/(\*\*[^*\n]+\*\*|`[^`\n]+`)/g).entries()) {
    if (n % 2 === 0) parent.append(word)
    else if (word.startsWith('*')) parent.append(node('strong',word.slice(2,-2)))
    else parent.append(node('code',word.slice(1,-1)))
  }
  return parent
}
function cells(line) {
  return line.trim().replace(/^\||\|$/g,'').split(/(?<!\\)\|/).map(x => x.trim().replace(/\\\|/g,'|'))
}
function table(lines, start, result) {
  if (!lines[start].includes('|') || !lines[start+1]?.includes('|')) return start
  const labels = cells(lines[start])
  const rule = cells(lines[start+1])
  if (rule.length<2 || labels.length!==rule.length || !rule.every(x => /^:?-{2,}:?$/.test(x))) return start
  const wrap = node('div',null,'tableWrap')
  wrap.tabIndex=0
  wrap.setAttribute('role','region')
  wrap.setAttribute('aria-label','回答中的表格')
  const data = node('table')
  const heads = data.createTHead().insertRow()
  for (const label of labels) {
    const th = inline(node('th'),label)
    th.scope = 'col'
    heads.append(th)
  }
  const body = data.createTBody()
  let next=start+2
  while (next<lines.length && lines[next].includes('|')) {
    const values=cells(lines[next])
    if (values.length!==labels.length) break
    const row=body.insertRow()
    for (const value of values) inline(row.insertCell(),value)
    next++
  }
  wrap.append(data)
  result.append(wrap)
  return next
}
export function format(answer) {
  const out = document.createDocumentFragment()
  const lines = answer.replace(/\r\n?/g,'\n').split('\n')
  let list
  for (let i=0;i<lines.length;i++) {
    const raw=lines[i], trimmed=raw.trim()
    if (!trimmed) { list=null; continue }
    if (trimmed.startsWith('```')) {
      list=null
      const lang=trimmed.slice(3).trim()
      const block=[]
      while (++i<lines.length && !lines[i].trim().startsWith('```')) block.push(lines[i])
      const source=block.join('\n')
      const top=node('div',null,'codeHead')
      top.append(node('span',lang || '代码'),button('复制代码',async () => {
        try { await navigator.clipboard.writeText(source); notice('代码已复制') }
        catch { notice('请选中代码复制') }
      },'copy'))
      const box=node('div',null,'snippet')
      box.append(top,node('pre',source))
      out.append(box)
      continue
    }
    const point=trimmed.match(/^([-*+]|\d{1,5}[.)])\s+(.+)/)
    if (point) {
      const ordered=/^\d/.test(point[1]), tag=ordered?'ol':'ul'
      if (!list || list.localName!==tag) {
        list=node(tag)
        if (ordered) list.start=parseInt(point[1],10)
        out.append(list)
      }
      list.append(inline(node('li'),point[2]))
      continue
    }
    list=null
    const next=table(lines,i,out)
    if (next!==i) { i=next-1; continue }
    const title = trimmed.match(/^#{1,6}\s+(.+)/)
    if (title) out.append(inline(node(trimmed.startsWith('###')?'h4':'h3'),title[1]))
    else if (/^---+$/.test(trimmed)) out.append(node('hr'))
    else out.append(inline(node('p'),raw))
  }
  return out
}
