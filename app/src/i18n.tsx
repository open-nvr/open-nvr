import { createContext, Fragment, useContext, useEffect, useMemo, useState, type ReactNode } from 'react'
import { translations as englishTranslations } from './locales/en'
import { translations as frenchTranslations } from './locales/fr'
import { translations as germanTranslations } from './locales/de'
import type { Language, Translate, TranslationCatalog } from './locales/types'

export type { Language, Translate, TranslationCatalog } from './locales/types'

const STORAGE_KEY = 'opennvr.language'

const translations: Record<Language, TranslationCatalog> = {
  en: englishTranslations,
  fr: frenchTranslations,
  de: germanTranslations,
}

function getInitialLanguage(): Language {
  try {
    const stored = localStorage.getItem(STORAGE_KEY)
    if (stored === 'en' || stored === 'fr' || stored === 'de') return stored
  } catch {
    // Storage may be unavailable in private browsing.
  }

  const browser = navigator.language.toLowerCase()
  if (browser.startsWith('fr')) return 'fr'
  if (browser.startsWith('de')) return 'de'
  return 'en'
}

type I18nContextValue = {
  language: Language
  setLanguage: (language: Language) => void
  t: Translate
}

const I18nContext = createContext<I18nContextValue | null>(null)

export function I18nProvider({ children }: { children: ReactNode }) {
  const [language, setLanguageState] = useState<Language>(getInitialLanguage)
  const setLanguage = (next: Language) => setLanguageState(next)

  useEffect(() => {
    try {
      localStorage.setItem(STORAGE_KEY, language)
    } catch {
      // Storage may be unavailable in private browsing.
    }
    document.documentElement.lang = language
  }, [language])

  const value = useMemo<I18nContextValue>(() => ({
    language,
    setLanguage,
    t: (key, values) => {
      const text = translations[language][key] ?? translations.en[key] ?? key
      return values ? text.replace(/\{\{(\w+)\}\}/g, (_, name: string) => String(values[name] ?? `{{${name}}}`)) : text
    },
  }), [language])

  return <I18nContext.Provider value={value}>{children}</I18nContext.Provider>
}

export function useTranslation() {
  const context = useContext(I18nContext)
  if (!context) throw new Error('useTranslation must be used inside I18nProvider')
  return context
}

/**
 * A translated sentence with elements inside it.
 *
 * `Press <b>Save</b> to keep it` cannot be three keys: the words around
 * the bold one are in a different order in another language, and a
 * translator given "Press", "Save" and "to keep it" cannot move them.
 * So the sentence stays whole in the catalogue, with tags naming the
 * parts, and the caller says what each tag becomes:
 *
 *   rich(t(key, { n }), { b: c => <b>{c}</b>, cam: () => <CameraChip /> })
 *
 * `<b>text</b>` passes its text to the handler; `<cam/>` inserts a node.
 * Tags do not nest. A tag with no handler is shown as written, so a
 * value that happens to contain `<` is never lost.
 */
export function rich(text: string, parts: Record<string, (children: string) => ReactNode>): ReactNode {
  const out: ReactNode[] = []
  const tag = /<(\w+)\s*\/>|<(\w+)>([\s\S]*?)<\/\2>/g
  let last = 0
  for (let m = tag.exec(text); m; m = tag.exec(text)) {
    const name = m[1] ?? m[2]
    const render = parts[name]
    if (!render) continue
    if (m.index > last) out.push(text.slice(last, m.index))
    out.push(<Fragment key={out.length}>{render(m[3] ?? '')}</Fragment>)
    last = m.index + m[0].length
  }
  if (last < text.length) out.push(text.slice(last))
  return out.length === 1 && typeof out[0] === 'string' ? out[0] : <>{out}</>
}

export function getDateLocale(language: Language) {
  if (language === 'fr') return 'fr-FR'
  if (language === 'de') return 'de-DE'
  return 'en-US'
}

/**
 * Dates and times in the language the operator picked.
 *
 * `getDateLocale` has been exported since the catalogues landed and was
 * never called once: every `toLocaleTimeString([], …)` in the app passes
 * an empty locale list, which means "whatever the BROWSER is set to".
 * So an operator who selects Français still reads `02:02 PM` — a format
 * France does not use — because their Chrome is American. The language
 * switcher translates the labels around the timestamp and not the
 * timestamp itself.
 *
 * These helpers close that. They take anything a timestamp arrives as
 * (ISO string, epoch ms, Date, or nothing at all) so call sites stop
 * wrapping everything in `new Date(...)`, and an unparseable value
 * returns the em dash rather than `Invalid Date`.
 */
const _d = (value: string | number | Date | null | undefined): Date | null => {
  if (value === null || value === undefined || value === '') return null
  const d = value instanceof Date ? value : new Date(value)
  return Number.isNaN(d.getTime()) ? null : d
}

export type DateFormatters = {
  /** Locale BCP-47 tag, for the rare caller that needs Intl directly. */
  locale: string
  time: (v: string | number | Date | null | undefined, o?: Intl.DateTimeFormatOptions) => string
  date: (v: string | number | Date | null | undefined, o?: Intl.DateTimeFormatOptions) => string
  dateTime: (v: string | number | Date | null | undefined, o?: Intl.DateTimeFormatOptions) => string
  /**
   * Thousands separators, which are a language too: 12,000 in English is
   * 12 000 in French. `n.toLocaleString()` has the same defect as the
   * date calls — it asks the browser, not the operator — and it is easy
   * to miss because the number is still readable when it is wrong.
   */
  number: (v: number | null | undefined, o?: Intl.NumberFormatOptions) => string
}

/** Build formatters for a language. Use `useDateFormat()` inside a
 *  component; this exists for the module-level helpers that cannot call
 *  a hook and must be handed the language instead. */
export function dateFormatters(language: Language): DateFormatters {
  const locale = getDateLocale(language)
  return {
    locale,
    time: (v, o) => _d(v)?.toLocaleTimeString(
      locale, o ?? { hour: '2-digit', minute: '2-digit' }) ?? '—',
    date: (v, o) => _d(v)?.toLocaleDateString(locale, o) ?? '—',
    dateTime: (v, o) => _d(v)?.toLocaleString(locale, o) ?? '—',
    number: (v, o) =>
      typeof v === 'number' && Number.isFinite(v) ? v.toLocaleString(locale, o) : '—',
  }
}

export function useDateFormat(): DateFormatters {
  const { language } = useTranslation()
  return useMemo(() => dateFormatters(language), [language])
}
