// Only our own path definitions reach the SVG parser. Chat data stays in text nodes.
const paths = {
  panel:'M5 3h14a2 2 0 0 1 2 2v14a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2M9 3v18',
  plus:'M12 5v14M5 12h14',
  search:'M17 10a7 7 0 1 1-14 0 7 7 0 0 1 14 0M15 15l6 6',
  chat:'M7 18l-4 3V7a3 3 0 0 1 3-3h12a3 3 0 0 1 3 3v8a3 3 0 0 1-3 3H7Z',
  box:'M3 7l9-5 9 5v10l-9 5-9-5V7Zm0 0 9 5 9-5M12 12v10',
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

export function ask({title, content, field, submit='确定', action, lock=false}) {
  const modal = el('modal')
  const form = modal.querySelector('form')
  el('modalTitle').textContent = title
  el('modalBody').replaceChildren(...[content,field].filter(Boolean))
  el('confirm').textContent = submit
  el('confirm').disabled = false
  el('cancel').hidden = lock || !action
  el('cancel').onclick = () => modal.close()
  el('error').textContent = ''
  modal.oncancel = e => { if (lock || el('confirm').disabled) e.preventDefault() }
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

// Support minimal, safe formatting for snippets. Never trust model-generated HTML.
export function format(answer) {
  const frag = document.createDocumentFragment()
  for (const [i, part] of answer.split('```').entries()) {
    if (i % 2) {
      frag.append(node('pre',part.replace(/^[\w+-]*\n/,'')))
      continue
    }
    const pieces = part.split(/(\*\*[^*\n]+\*\*|`[^`\n]+`)/g)
    for (const [p, piece] of pieces.entries()) {
      if (p % 2 === 0) frag.append(piece)
      else if (piece.startsWith('*')) frag.append(node('strong',piece.slice(2,-2)))
      else frag.append(node('code',piece.slice(1,-1)))
    }
  }
  return frag
}
