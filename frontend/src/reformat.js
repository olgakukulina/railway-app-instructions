import JSZip from 'jszip'

const W = 'http://schemas.openxmlformats.org/wordprocessingml/2006/main'
const PART = 'word/document.xml'
const all = (node, name) => Array.from(node.getElementsByTagNameNS(W, name))
const child = (node, name) => node && Array.from(node.children).find(e => e.namespaceURI === W && e.localName === name)
const attr = (node, name = 'val') => node?.getAttributeNS(W, name)
const enabled = node => !!node && !['false', 'off', '0'].includes(attr(node))
const create = (node, name) => node.ownerDocument.createElementNS(W, 'w:' + name)
const paragraphKeys = ['keepNext', 'keepLines', 'widowControl', 'spacing', 'ind', 'jc']
const runKeys = ['rFonts', 'b', 'i', 'color', 'sz', 'szCs']
const order = {
  pPr: 'pStyle keepNext keepLines pageBreakBefore framePr widowControl numPr suppressLineNumbers pBdr shd tabs suppressAutoHyphens kinsoku wordWrap overflowPunct topLinePunct autoSpaceDE autoSpaceDN bidi adjustRightInd snapToGrid spacing ind contextualSpacing mirrorIndents suppressOverlap jc textDirection textAlignment textboxTightWrap outlineLvl divId cnfStyle rPr sectPr pPrChange'.split(' '),
  rPr: 'rStyle rFonts b bCs i iCs caps smallCaps strike dstrike outline shadow emboss imprint noProof snapToGrid vanish webHidden color spacing w kern position sz szCs highlight u effect bdr shd fitText vertAlign rtl cs em lang eastAsianLayout specVanish oMath rPrChange'.split(' '),
}

async function readXml(zip, path) {
  const part = zip.file(path)
  if (!part) return null
  const xml = await part.async('string')
  if (/<!DOCTYPE/i.test(xml)) throw new Error('Недопустимый формат XML.')
  const doc = new DOMParser().parseFromString(xml, 'application/xml')
  if (doc.querySelector('parsererror')) throw new Error('Ошибка чтения XML документа.')
  return doc
}

// Resolve defaults, inherited Word styles and direct formatting, in that order.
function styleResolver(styles, theme) {
  const fonts = {}
  for (const kind of ['major', 'minor']) {
    const font = theme?.getElementsByTagNameNS('*', kind + 'Font')[0]
    fonts[kind] = font?.getElementsByTagNameNS('*', 'latin')[0]?.getAttribute('typeface')
  }
  const definitions = new Map(all(styles, 'style').map(s => [attr(s, 'styleId'), s]))
  const normal = [...definitions.values()].find(s => attr(s, 'type') === 'paragraph' && attr(s, 'default') === '1')
  const defaults = all(styles, 'docDefaults')[0]
  return (paragraph, run) => {
    const p = child(paragraph, 'pPr')
    const r = child(run, 'rPr')
    const style = definitions.get(attr(child(p, 'pStyle'))) || normal
    const props = {}
    function merge(node) {
      if (node) for (const e of node.children) if (e.namespaceURI === W) props[e.localName] = e
    }
    function inherit(current, seen = new Set()) {
      if (!current || seen.has(current)) return
      seen.add(current)
      inherit(definitions.get(attr(child(current, 'basedOn'))), seen)
      merge(child(current, 'pPr'))
      merge(child(current, 'rPr'))
    }
    merge(child(child(defaults, 'pPrDefault'), 'pPr'))
    merge(child(child(defaults, 'rPrDefault'), 'rPr'))
    inherit(style)
    merge(p)
    inherit(definitions.get(attr(child(r, 'rStyle'))))
    merge(r)
    if (props.rFonts) {
      props.rFonts = props.rFonts.cloneNode(false)
      for (const key of ['ascii', 'hAnsi']) {
        const face = fonts[attr(props.rFonts, key + 'Theme')?.slice(0, 5)]
        if (face) {
          props.rFonts.removeAttributeNS(W, key + 'Theme')
          props.rFonts.setAttributeNS(W, 'w:' + key, face)
        }
      }
    }
    return { props, name: attr(child(style, 'name')) || '' }
  }
}

function describe(p, text, props, name) {
  let parent = p.parentElement
  while (parent && parent.localName !== 'tc') parent = parent.parentElement
  const heading = /^(?:heading|заголовок)\s*([1-9])/i.exec(name)
  const level = Number(heading?.[1]) || (Number(attr(props.outlineLvl)) + 1 || 0)
  let role = 'body'
  if (parent) {
    const row = parent?.parentElement
    role = enabled(child(child(row, 'trPr'), 'tblHeader')) || row === child(row?.parentElement, 'tr') ? 'header' : 'cell'
  } else if (level && level <= 9) role = 'heading'
  else if (/^(title|название)$/i.test(name)) role = 'title'
  else if (/^(caption|подпись|название объекта)$/i.test(name)) role = 'caption'
  else if (props.numPr) role = 'list'
  return {
    role, level: role === 'heading' ? level : 0,
    size: Number(attr(props.sz)) || 0,
    alignment: ['left', 'center', 'right', 'both'].indexOf(attr(props.jc)),
    bold: enabled(props.b), italic: enabled(props.i),
    uppercase: /[А-ЯЁA-Z]/.test(text) && text === text.toUpperCase(),
  }
}

async function analyze(file) {
  if (!file || !/\.docx$/i.test(file.name) || !file.size || file.size > 40 * 1024 ** 2)
    throw new Error('Выберите непустой DOCX до 40 МБ.')
  let zip
  try {
    zip = await JSZip.loadAsync(await file.arrayBuffer())
  } catch {
    throw new Error('Не удалось открыть «' + file.name + '». Проверьте формат DOCX и защиту паролем.')
  }
  const doc = await readXml(zip, PART)
  if (!doc || !all(doc, 'body').length || zip.file('word/vbaProject.bin'))
    throw new Error('Нужен документ Word DOCX без макросов.')
  const resolve = styleResolver(await readXml(zip, 'word/styles.xml') || doc, await readXml(zip, 'word/theme/theme1.xml'))
  const groups = new Map()
  let position = 0
  for (const p of all(doc, 'p')) {
    const runs = Array.from(p.children).filter(r => r.namespaceURI === W && r.localName === 'r' && child(r, 't'))
    const text = runs.map(r => child(r, 't').textContent).join('').trim()
    if (!text) continue
    const main = runs.reduce((a, b) => a.textContent.length >= b.textContent.length ? a : b)
    const { props, name } = resolve(p, main)
    const info = describe(p, text, props, name)
    const key = JSON.stringify([info, name, ...[...runKeys, ...paragraphKeys].map(k =>
      props[k] && Array.from(props[k].attributes, a => [a.localName, a.value]))])
    if (!groups.has(key)) groups.set(key, { info, props, items: [], length: 0, firstPosition: position })
    const group = groups.get(key)
    group.items.push({ p, runs })
    group.length += text.length
    position++
  }
  if (!position) throw new Error('В файле «' + file.name + '» не найдены текстовые абзацы.')
  const ordered = [...groups.values()].sort((a, b) => b.items.length - a.items.length)
  const profiles = ordered.slice(0, 48).map(g => ({
    ...g.info, count: g.items.length, averageLength: Math.round(g.length / g.items.length), firstPosition: g.firstPosition,
  }))
  return { zip, doc, groups: ordered, profiles, total: position }
}

// Copy only formatting attributes. Never import template nodes, relationships or numbering.
function transfer(node, type, keys, props) {
  let target = child(node, type)
  for (const key of keys) {
    if (!props[key]) continue
    const value = create(node, key)
    for (const a of props[key].attributes) {
      if (a.namespaceURI === W) value.setAttributeNS(W, 'w:' + a.localName, a.value)
    }
    if (!target) {
      target = create(node, type)
      node.prepend(target)
    }
    const old = child(target, key)
    if (old) old.replaceWith(value)
    else {
      const sequence = order[type]
      const next = Array.from(target.children).find(e => sequence.indexOf(e.localName) > sequence.indexOf(key))
      target.insertBefore(value, next || null)
    }
  }
}

function formatGroup(group, sample) {
  const inTable = g => ['cell', 'header'].includes(g.info.role)
  if (!sample || inTable(group) !== inTable(sample)) return 0
  const props = { ...sample.props }
  // Word omits default left alignment and zero indents. Override old direct values.
  const defaults = {
    jc: { val: 'left' }, ind: { left: '0', right: '0', firstLine: '0' },
    spacing: { before: '0', after: '0', line: '240', lineRule: 'auto' },
    b: { val: '0' }, i: { val: '0' },
  }
  for (const [key, values] of Object.entries(defaults)) {
    if (props[key] || !group.props[key]) continue
    props[key] = create(group.items[0].p, key)
    for (const [name, value] of Object.entries(values)) props[key].setAttributeNS(W, 'w:' + name, value)
  }
  for (const { p, runs } of group.items) {
    transfer(p, 'pPr', paragraphKeys.filter(k => k !== 'ind' || group.info.role !== 'list'), props)
    for (const r of runs) {
      const current = child(r, 'rPr')
      const keys = runKeys.filter(k => {
        if (k === 'b' || k === 'i') {
          // Keep inline emphasis when the paragraph has mixed formatting.
          return runs.length === 1 || !child(current, k) || enabled(child(current, k)) === enabled(group.props[k])
        }
        return true
      })
      transfer(r, 'rPr', keys, props)
    }
  }
  return group.items.length
}

export async function reformatDocument(sourceFile, sampleFile, match) {
  const source = await analyze(sourceFile)
  const sample = await analyze(sampleFile)
  const { matches } = await match({ source: source.profiles, sample: sample.profiles })
  const before = source.doc.documentElement.textContent
  let formatted = 0
  matches.forEach((index, i) => {
    formatted += formatGroup(source.groups[i], sample.groups[index])
  })
  if (!formatted) throw new Error('ИИ не нашёл подходящих стилей. Попробуйте другой образец.')
  const margins = child(all(sample.doc, 'sectPr').at(-1), 'pgMar')
  if (margins) {
    for (const section of all(source.doc, 'sectPr')) {
      let page = child(section, 'pgMar')
      if (!page) {
        page = create(section, 'pgMar')
        const size = child(section, 'pgSz')
        if (size) size.after(page)
        else section.insertBefore(page, child(section, 'cols') || child(section, 'docGrid') || null)
      }
      for (const key of ['top', 'right', 'bottom', 'left']) {
        const value = attr(margins, key)
        if (value) page.setAttributeNS(W, 'w:' + key, value)
      }
    }
  }
  const xml = new XMLSerializer().serializeToString(source.doc)
  const check = new DOMParser().parseFromString(xml, 'application/xml')
  if (check.querySelector('parsererror') || check.documentElement.textContent !== before)
    throw new Error('Проверка содержимого не пройдена. Файл не сохранён.')
  source.zip.file(PART, xml)
  const blob = await source.zip.generateAsync({
    type: 'blob', compression: 'DEFLATE',
    mimeType: 'application/vnd.openxmlformats-officedocument.wordprocessingml.document',
  })
  return { blob, formatted, total: source.total }
}
