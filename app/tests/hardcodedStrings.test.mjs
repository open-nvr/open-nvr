// Text the UI shows must come from the translation catalogue.
//
// The catalogue tests on the server prove every key the UI asks for is
// defined in every language. A string that never asks is invisible to
// them: `<Button>Save</Button>` reads "Save" in French and German and
// nothing fails. Issue #1447 found about two thousand of those; this
// keeps the count at zero.
//
// A string that is not language (a protocol name, an example address)
// is marked `i18n-ignore` where it is written. See
// scripts/find-hardcoded-strings.mjs.

import test from 'node:test'
import assert from 'node:assert/strict'
import { scan, scanSource } from '../scripts/find-hardcoded-strings.mjs'

test('no view shows text that bypasses the catalogue', () => {
  const findings = scan()
  const shown = findings.slice(0, 40).map(f => `  ${f.file}:${f.line}  ${f.kind}  ${f.text}`)
  assert.equal(findings.length, 0,
    `${findings.length} hardcoded strings. Use t('…') and add the key to `
    + `en.ts and fr.ts, or mark text that is not language with i18n-ignore:\n${shown.join('\n')}`)
})

// A guard that cannot fail is decoration. Each shape the scanner exists
// for, written the wrong way, has to be reported; the right way, not.
const find = (body) => scanSource('src/Fixture.tsx',
  `export function F({ t, ok, n }) {\n${body}\n}\n`).map(f => f.text)

test('the scanner reports each shape of hardcoded text', () => {
  assert.deepEqual(find('return <b>Save changes</b>'), ['Save changes'])
  assert.deepEqual(find('return <input placeholder="Search cameras" />'), ['Search cameras'])
  assert.deepEqual(find('return <i>{ok ? "Armed" : "Disarmed"}</i>'), ['Armed', 'Disarmed'])
  assert.deepEqual(find('return <i>{`${n} cameras offline`}</i>'), ['{} cameras offline'])
  assert.deepEqual(find('const tabs = [{ label: "Video" }]; return tabs'), ['Video'])
  assert.deepEqual(find('setError("Could not load the cameras."); return null'), ['Could not load the cameras.'])
})

test('the scanner leaves translated and non-language text alone', () => {
  assert.deepEqual(find('return <b>{t("common.save")}</b>'), [])
  assert.deepEqual(find('return <input placeholder={t("search.placeholder")} className="flex gap-2" />'), [])
  assert.deepEqual(find('return <i>{ok ? t("a.b") : "—"}</i>'), [])
  assert.deepEqual(find('// i18n-ignore\nreturn <b>RTSP</b>'), [])
  assert.deepEqual(find('console.warn("The stream did not start."); return null'), [])
})
