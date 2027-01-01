export type Language = 'en' | 'fr' | 'de'

export type TranslationCatalog = Record<string, string>

/** The `t` that `useTranslation()` returns. A helper outside a component
 *  cannot call the hook, so it takes this as a parameter instead. */
export type Translate = (key: string, values?: Record<string, string | number>) => string
