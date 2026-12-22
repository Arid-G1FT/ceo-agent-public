const get = id => document.getElementById(id)
const labels = { MATCH: '匹配', MISMATCH: '不匹配', MISSING: '待选择' }
let results = {}
let selected = 'record'
let revision = 0

function show() {
  const names = Object.keys(results)
  get('count').textContent = names.filter(k => results[k].status === 'MATCH').length + ' / ' + names.length + ' 匹配'
  get('files').replaceChildren(...names.map(key => {
    const button = document.createElement('button')
    const row = results[key]
    button.textContent = row.name
    button.setAttribute('aria-current', String(key === selected))
    const state = document.createElement('small')
    state.dataset.status = row.status
    state.textContent = labels[row.status]
    button.append(state)
    button.onclick = () => { selected = key; show(); get('files').querySelector('[aria-current=true]').focus() }
    return button
  }))
  const row = results[selected]
  get('name').textContent = row.name
  get('detail').dataset.status = row.status
  get('state').textContent = labels[row.status]
  get('expectedSize').textContent = ' / ' + row.expected_bytes.toLocaleString() + ' 字节'
  get('source').textContent = (row.copy ? '所选副本' : '当前文件') +
    (row.actual_bytes === null ? '' : ' / ' + row.actual_bytes.toLocaleString() + ' 字节')
  get('expected').textContent = row.expected
  get('actual').textContent = row.actual || '尚未读取文件'
  get('graphic').replaceChildren()
  for (const value of [row.expected, row.actual]) {
    for (let i = 0; i < 32; i++) {
      const bar = document.createElement('i')
      const byte = value?.slice(i * 2, i * 2 + 2)
      bar.className = byte ? 'b' + Math.floor(parseInt(byte, 16) / 32) : 'empty'
      if (value === row.actual && byte && row.expected.slice(i * 2, i * 2 + 2) !== byte) bar.classList.add('changed')
      get('graphic').append(bar)
    }
  }
  get('notice').textContent = row.status === 'MISSING' ? '请选择与清单同名的文件，单个文件不超过 1 MiB。'
    : row.status === 'MISMATCH' ? '摘要与留档不一致。请核对文件版本及换行符，保留原件。'
      : '两行分别显示基准与当前文件的摘要特征，完整摘要见上方。'
}

async function check(file) {
  const current = ++revision
  const key = selected
  get('compare').disabled = true
  get('notice').textContent = '正在核对…'
  try {
    if (file && file.size > 1024 * 1024) throw new Error('size')
    const response = file ? await fetch('/verify/' + key, { method: 'POST', body: file }) : await fetch('/checks')
    if (!response.ok) throw new Error('verification unavailable')
    const data = await response.json()
    if (current !== revision) return
    if (file) results[key] = { ...data, copy: true }
    else results = data
    show()
  } catch (error) {
    if (current !== revision) return
    get('notice').textContent = error.message === 'size' ? '文件超过 1 MiB，本次未核验。' : '本次未核验。请检查本机核验服务并重试。'
  } finally {
    if (current === revision) get('compare').disabled = !results[selected]
  }
}
get('reload').onclick = () => check()
get('compare').onclick = () => get('copy').click()
get('copy').onchange = event => {
  const file = event.target.files[0]
  if (file) check(file)
  event.target.value = ''
}
check()
