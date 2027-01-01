// Lists the text the UI shows that never goes through t().
//
// The catalogue tests on the server prove that every key the UI asks
// for exists in every language. They cannot see a string that never
// asks: `<Button>Save</Button>` is English in every language and no
// test fails. This walks the source with the TypeScript compiler and
// reports those strings, so the check is on the syntax tree and not on
// a pattern that a line break defeats.
//
//   node scripts/find-hardcoded-strings.mjs            one line per finding
//   node scripts/find-hardcoded-strings.mjs --json     the same, as JSON
//   node scripts/find-hardcoded-strings.mjs src/views/Search.tsx
//
// A string that must stay as it is (a product name, a protocol, a unit,
// an example value) is marked where it is written:
//
//   <span>{/* i18n-ignore */}RTSP</span>        on the same line, or
//   // i18n-ignore                               on the line above, or
//   // i18n-ignore-start … // i18n-ignore-end    around a table of them
//
// tests/hardcodedStrings.test.mjs runs this over src/ and fails on any
// finding.

import { readFileSync, readdirSync, statSync } from 'node:fs'
import { dirname, join, relative, resolve, sep } from 'node:path'
import { fileURLToPath } from 'node:url'
import ts from 'typescript'

const APP = resolve(dirname(fileURLToPath(import.meta.url)), '..')
const SRC = join(APP, 'src')

/** JSX attributes whose value a person reads. */
const TEXT_ATTRIBUTES = new Set([
  'title', 'placeholder', 'alt', 'label', 'caption', 'description', 'hint',
  'tooltip', 'helperText', 'helpText', 'emptyText', 'emptyMessage', 'message',
  'confirmLabel', 'cancelLabel', 'confirmText', 'cancelText', 'subtitle',
  'heading', 'summary', 'text', 'note', 'prefix', 'suffix', 'unit', 'body',
  'aria-label', 'aria-description', 'aria-placeholder', 'aria-valuetext',
  'aria-roledescription',
])

/** Object properties whose value a person reads. */
const TEXT_PROPERTIES = new Set([
  'title', 'label', 'text', 'hint', 'message', 'description', 'placeholder',
  'tooltip', 'subtitle', 'heading', 'caption', 'summary', 'helpText',
  'helperText', 'emptyText', 'note', 'body', 'detail', 'error', 'warning',
  'confirmLabel', 'cancelLabel', 'short', 'long', 'name', 'blurb', 'why',
  'what', 'help', 'explain', 'reason',
])

/** Calls whose string arguments nobody using the product reads. */
const SILENT_CALLS = /^(t|translate|console\.\w+|require|import|Symbol|RegExp|(document|el|node|root|\w+Ref\.current)\.(querySelector(All)?|getElementById|createElement(NS)?|getAttribute|setAttribute|removeAttribute|addEventListener|removeEventListener|closest|matches)|window\.(addEventListener|removeEventListener|open)|localStorage\.\w+|sessionStorage\.\w+|\w*[sS]torage\.\w+|URLSearchParams|\w+\.(get|set|has|append|delete|startsWith|endsWith|includes|indexOf|split|join|replace|replaceAll|match|test|localeCompare|padStart|padEnd|toLocaleString|toLocaleDateString|toLocaleTimeString|classList\.\w+|searchParams\.\w+|headers\.\w+|setRequestHeader)|clsx|cn|cx|fetch|api\w*|apiFetch|request|navigate|useNavigate|Link|encodeURIComponent|decodeURIComponent|parseInt|parseFloat|Number|Date|Intl\.\w+|JSON\.\w+|Object\.\w+|hasPermission|can|hasScope|useQuery|useMutation|invalidateQueries|queryKey|createContext|lazy|matchMedia|getContext|dispatchEvent|CustomEvent|Event|postMessage|BroadcastChannel|Worker|URL|Blob|File|Headers|Request|Response|WebSocket|EventSource|AbortSignal\.\w+|performance\.\w+)$/

/** Two or more letters in a row: the smallest thing worth translating. */
const HAS_WORD = /\p{L}{2,}/u

/** Things that are text but not language. */
function isNotLanguage(text) {
  const s = text.trim()
  if (!HAS_WORD.test(s)) return true
  // A translation key, a permission, a dotted path: `alerts.muteUntilOn`.
  if (/^[a-z][\w-]*(\.[\w-]+)+$/i.test(s) && !/\s/.test(s)) return true
  // A URL, a path, a route, a MIME type, an env var, an HTML entity.
  if (/^(https?:|wss?:|rtsps?:|rtmps?:|mailto:|data:|blob:|\/|\.\/|\.\.\/|#)/.test(s)) return true
  if (/^[\w.+-]+\/[\w.+*-]+$/.test(s)) return true
  if (/^[A-Z][A-Z0-9_]{2,}$/.test(s) && s.includes('_')) return true
  if (/^&\w+;$/.test(s)) return true
  return false
}

/** A literal outside JSX and outside a named property is reported only
 *  when it reads as prose: at least two words, one of them starting a
 *  sentence or ending one. `'camera_id'` and `'flex gap-2'` are not. */
function readsAsProse(text) {
  const s = text.trim()
  if (isNotLanguage(s)) return false
  const words = s.split(/\s+/).filter(w => /\p{L}/u.test(w))
  // One word is reported only when it is written as a word: `'Error'`,
  // `'Saving…'`. `'error'` is a state and `'GET'` a method.
  if (words.length < 2) return /^\p{Lu}\p{Ll}{2,}(…|\.\.\.)?$/u.test(s)
  if (/^[a-z0-9:[\]()/_.%!*&>~+-]+( [a-z0-9:[\]()/_.%!*&>~+#,-]+)*$/.test(s) && /[-:[\]/]/.test(s)) return false // class names
  if (!/^[\p{Lu}“"'(¿¡0-9]/u.test(s) && !/[.!?…:]$/.test(s)) return false
  // SQL, selectors, format strings, shell.
  if (/^(SELECT|INSERT|UPDATE|DELETE|Bearer|Basic) /.test(s)) return false
  return true
}

function walkFiles(dir, out = []) {
  for (const name of readdirSync(dir)) {
    const path = join(dir, name)
    if (statSync(path).isDirectory()) {
      if (name === 'locales' || name === 'node_modules') continue
      walkFiles(path, out)
    } else if (/\.tsx?$/.test(name) && !/\.d\.ts$/.test(name) && !/\.test\.tsx?$/.test(name)) {
      out.push(path)
    }
  }
  return out
}

function calleeName(node) {
  if (ts.isIdentifier(node)) return node.text
  if (ts.isPropertyAccessExpression(node)) return `${calleeName(node.expression)}.${node.name.text}`
  if (ts.isNonNullExpression(node) || ts.isParenthesizedExpression(node)) return calleeName(node.expression)
  if (node.kind === ts.SyntaxKind.ThisKeyword) return 'this'
  if (node.kind === ts.SyntaxKind.ImportKeyword) return 'import'
  return '?'
}

/** The text of a literal or of the fixed parts of a template. */
function literalText(node) {
  if (ts.isStringLiteral(node) || ts.isNoSubstitutionTemplateLiteral(node)) return node.text
  if (ts.isTemplateExpression(node)) {
    return node.head.text + node.templateSpans.map(s => '{}' + s.literal.text).join('')
  }
  return null
}

export function scanFile(path) {
  return scanSource(path, readFileSync(path, 'utf8'))
}

/** The same check on text that is not on disk, for the test that proves
 *  this still finds what it is there to find. */
export function scanSource(path, source) {
  const sf = ts.createSourceFile(path, source, ts.ScriptTarget.Latest, true,
    path.endsWith('x') ? ts.ScriptKind.TSX : ts.ScriptKind.TS)
  const lines = source.split(/\r?\n/)
  const findings = []
  const file = relative(APP, path).split(sep).join('/')

  // Lines between `i18n-ignore-start` and `i18n-ignore-end`, for a table
  // of values that are not language (browser names, stored codes).
  const blocked = new Set()
  for (let i = 0, open = false; i < lines.length; i++) {
    if (/i18n-ignore-start/.test(lines[i])) open = true
    if (open) blocked.add(i)
    if (/i18n-ignore-end/.test(lines[i])) open = false
  }
  const ignored = (line) => blocked.has(line)
    || /i18n-ignore/.test(lines[line] ?? '') || /i18n-ignore/.test(lines[line - 1] ?? '')

  const report = (node, kind, text) => {
    const line = sf.getLineAndCharacterOfPosition(node.getStart(sf)).line
    if (ignored(line)) return
    findings.push({ file, line: line + 1, kind, text: text.replace(/\s+/g, ' ').trim() })
  }

  /** How a literal is used, from the nodes around it. */
  function context(node) {
    let child = node
    let parent = node.parent
    // Through the wrappers that pass a value along unchanged.
    while (parent) {
      if (ts.isParenthesizedExpression(parent) || ts.isAsExpression(parent)
        || ts.isNonNullExpression(parent) || ts.isSatisfiesExpression?.(parent)) {
        child = parent; parent = parent.parent; continue
      }
      if (ts.isConditionalExpression(parent) && parent.condition !== child) {
        child = parent; parent = parent.parent; continue
      }
      if (ts.isBinaryExpression(parent)) {
        const op = parent.operatorToken.kind
        const passes = op === ts.SyntaxKind.BarBarToken || op === ts.SyntaxKind.QuestionQuestionToken
          || op === ts.SyntaxKind.PlusToken
          || (op === ts.SyntaxKind.AmpersandAmpersandToken && parent.right === child)
        if (passes) { child = parent; parent = parent.parent; continue }
        return { kind: 'compare' }
      }
      if (ts.isTemplateSpan(parent)) { child = parent.parent; parent = child.parent; continue }
      break
    }
    if (!parent) return { kind: 'other' }
    if (ts.isJsxExpression(parent)) {
      const holder = parent.parent
      if (ts.isJsxAttribute(holder)) return { kind: 'attr', name: holder.name.getText(sf) }
      return { kind: 'jsx' }
    }
    if (ts.isJsxAttribute(parent)) return { kind: 'attr', name: parent.name.getText(sf) }
    if (ts.isPropertyAssignment(parent) && parent.initializer === child) {
      return { kind: 'prop', name: parent.name.getText(sf).replace(/^['"]|['"]$/g, '') }
    }
    if (ts.isPropertyAssignment(parent) || ts.isElementAccessExpression(parent)
      || ts.isCaseClause(parent) || ts.isLiteralTypeNode(parent)
      || ts.isImportDeclaration(parent) || ts.isExportDeclaration(parent)
      || ts.isEnumMember(parent) || ts.isTypeOfExpression?.(parent)) return { kind: 'key' }
    if (ts.isCallExpression(parent) || ts.isNewExpression(parent)) {
      return { kind: 'call', name: calleeName(parent.expression) }
    }
    return { kind: 'other' }
  }

  function inTypePosition(node) {
    for (let p = node.parent; p; p = p.parent) {
      if (ts.isTypeNode(p) || ts.isInterfaceDeclaration(p) || ts.isTypeAliasDeclaration(p)) return true
      if (ts.isBlock(p) || ts.isSourceFile(p)) return false
    }
    return false
  }

  function visit(node) {
    if (ts.isJsxText(node)) {
      const text = node.text.replace(/&nbsp;/g, ' ')
      if (!isNotLanguage(text)) report(node, 'jsx-text', text)
    } else if (ts.isStringLiteral(node) || ts.isNoSubstitutionTemplateLiteral(node) || ts.isTemplateExpression(node)) {
      const text = literalText(node)
      if (text !== null && !inTypePosition(node) && !isNotLanguage(text)) {
        const c = context(node)
        if (c.kind === 'jsx') report(node, 'jsx-expr', text)
        else if (c.kind === 'attr') {
          if (TEXT_ATTRIBUTES.has(c.name)) report(node, `attr:${c.name}`, text)
        } else if (c.kind === 'prop') {
          if (TEXT_PROPERTIES.has(c.name) || readsAsProse(text)) report(node, `prop:${c.name}`, text)
        } else if (c.kind === 'call') {
          if (!SILENT_CALLS.test(c.name) && readsAsProse(text)) report(node, `call:${c.name}`, text)
        } else if (c.kind === 'other') {
          if (readsAsProse(text)) report(node, 'literal', text)
        }
      }
      if (ts.isTemplateExpression(node)) node.templateSpans.forEach(s => visit(s.expression))
      return
    }
    ts.forEachChild(node, visit)
  }
  visit(sf)
  return findings
}

export function scan(paths) {
  const files = paths?.length ? paths.map(p => resolve(APP, p)) : walkFiles(SRC)
  return files.flatMap(scanFile)
}

if (process.argv[1] && resolve(process.argv[1]) === fileURLToPath(import.meta.url)) {
  const args = process.argv.slice(2)
  const json = args.includes('--json')
  const findings = scan(args.filter(a => !a.startsWith('--')))
  if (json) {
    process.stdout.write(JSON.stringify(findings, null, 1) + '\n')
  } else {
    for (const f of findings) console.log(`${f.file}:${f.line}\t${f.kind}\t${f.text}`)
    const files = new Set(findings.map(f => f.file)).size
    console.error(`${findings.length} hardcoded strings in ${files} files`)
  }
  process.exitCode = findings.length ? 1 : 0
}
