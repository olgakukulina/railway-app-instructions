import { test } from 'node:test'
import assert from 'node:assert/strict'
import { JSDOM } from 'jsdom'
import JSZip from 'jszip'
import { reformatDocument } from '../src/reformat.js'

const { DOMParser, XMLSerializer } = new JSDOM().window
Object.assign(globalThis, { DOMParser, XMLSerializer })
const w = 'http://schemas.openxmlformats.org/wordprocessingml/2006/main'
const part = 'word/document.xml'

async function documentFile(body, margin, styles = '') {
  const zip = new JSZip()
  zip.file(part, `<w:document xmlns:w="${w}" xmlns:m="http://schemas.openxmlformats.org/officeDocument/2006/math">
    <w:body>${body}<w:sectPr><w:pgMar w:left="${margin}"/></w:sectPr></w:body></w:document>`)
  zip.file('word/styles.xml', `<w:styles xmlns:w="${w}">${styles}</w:styles>`)
  zip.file('word/media/image.png', 'image-' + margin)
  return new File([await zip.generateAsync({ type: 'uint8array' })], 'input.docx')
}

test('only style features leave the browser and the original content stays in place', async () => {
  const source = await documentFile(`
    <w:p><w:pPr><w:pStyle w:val="secret"/><w:numPr><w:numId w:val="7"/></w:numPr></w:pPr>
      <w:r><w:t>Исходный текст</w:t></w:r><w:r><w:rPr><w:i/></w:rPr><w:t>Важно</w:t></w:r>
      <m:oMath><m:r><m:t>x=2</m:t></m:r></m:oMath></w:p>
    <w:tbl><w:tr><w:tc><w:p><w:r><w:t>2,5‰</w:t></w:r></w:p></w:tc></w:tr></w:tbl>`, 100)
  const sample = await documentFile(`
    <w:tbl><w:tr><w:tc><w:p><w:r><w:rPr><w:b/></w:rPr><w:t>Шапка</w:t></w:r></w:p></w:tc></w:tr></w:tbl>
    <w:p><w:pPr><w:pStyle w:val="custom"/></w:pPr><w:r><w:t>Образец</w:t></w:r></w:p>`, 900,
    `<w:style w:styleId="base"><w:rPr><w:sz w:val="28"/></w:rPr></w:style>
    <w:style w:styleId="custom"><w:basedOn w:val="base"/><w:pPr><w:jc w:val="both"/></w:pPr></w:style>`)
  const result = await reformatDocument(source, sample, profiles => {
    assert.doesNotMatch(JSON.stringify(profiles), /secret|Исходный|Образец|2,5|Важно/)
    assert.equal(profiles.source[1].role, 'header')
    return { matches: [1, 0] }
  })
  assert.equal(result.formatted, 2)
  const zip = await JSZip.loadAsync(await result.blob.arrayBuffer())
  const doc = new DOMParser().parseFromString(await zip.file(part).async('string'), 'application/xml')
  const first = name => doc.getElementsByTagNameNS(w, name)[0]
  assert.equal(doc.documentElement.textContent.replace(/\s/g, ''), 'ИсходныйтекстВажноx=22,5‰')
  assert.equal(first('sz').getAttributeNS(w, 'val'), '28')
  assert.equal(first('jc').getAttributeNS(w, 'val'), 'both')
  assert.equal(first('numId').getAttributeNS(w, 'val'), '7')
  assert.equal(first('pgMar').getAttributeNS(w, 'left'), '900')
  assert.ok(first('i'))
  assert.ok(first('tc').getElementsByTagNameNS(w, 'b').length)
  assert.equal(await zip.file('word/media/image.png').async('string'), 'image-100')
})

test('empty samples and missing matches cannot yield a successful download', async () => {
  const file = await documentFile('<w:p><w:r><w:t>Текст</w:t></w:r></w:p>', 100)
  await assert.rejects(reformatDocument(file, await documentFile('', 100)), /не найдены/)
  await assert.rejects(reformatDocument(file, file, () => ({ matches: [-1] })), /не нашёл/)
})
