/**
 * Copyright (c) 2026 OpenNVR
 * SPDX-License-Identifier: AGPL-3.0-or-later
 *
 * The pieces every section of a settings page is built from, so each one
 * reads the same: a Panel with a status in its header, one line of
 * purpose, the controls, and a footer that says when something is unsaved
 * and offers Discard and Save.
 */
import type { ReactNode } from 'react'
import { Loader2 } from 'lucide-react'
import { clsx } from 'clsx'
import { Panel } from '../../components/ui/layout'
import { Button } from '../../components/ui'
import { useTranslation } from '../../i18n'

export function SettingsPanel({ title, icon, status, actions, description, children, footer, testId }: {
  title: ReactNode
  icon: ReactNode
  /** A short state for the header, usually a Badge. */
  status?: ReactNode
  /** Header controls that act at once (a switch). */
  actions?: ReactNode
  description?: ReactNode
  children?: ReactNode
  footer?: ReactNode
  testId?: string
}) {
  return (
    <Panel title={title} icon={icon} meta={status} actions={actions} data-testid={testId} flush>
      <div className="p-4 space-y-4">
        {description && <p className="text-sm text-[var(--text-dim)] max-w-3xl">{description}</p>}
        {children}
      </div>
      {footer}
    </Panel>
  )
}

/** Discard and Save under a section; Save is off until something changed. */
export function SettingsFooter({ dirty, busy, onSave, onDiscard, saveDisabled, children }: {
  dirty: boolean
  busy?: boolean
  onSave: () => void
  onDiscard?: () => void
  saveDisabled?: boolean
  /** Shown on the left, before the unsaved-changes note. */
  children?: ReactNode
}) {
  const { t } = useTranslation()
  return (
    <div className="flex flex-wrap items-center gap-2 px-4 py-2.5 border-t border-[var(--border)] bg-[color-mix(in_oklab,var(--bg-2)_55%,var(--panel-2))]">
      {children}
      {dirty && <span className="text-xs text-[var(--text-dim)]">{t('settingsUi.unsaved')}</span>}
      <div className="ml-auto flex items-center gap-2">
        {onDiscard && (
          <Button variant="ghost" disabled={!dirty || busy} onClick={onDiscard}>{t('settingsUi.discard')}</Button>
        )}
        <Button variant="primary" disabled={!dirty || busy || saveDisabled} onClick={onSave}>
          {busy && <Loader2 size={14} className="animate-spin" />}
          {busy ? t('common.saving') : t('common.save')}
        </Button>
      </div>
    </div>
  )
}

/** One choice of a set, as a card: title, one line of help, a radio. */
export function OptionCard({ name, checked, onChange, title, help, note, testId }: {
  name: string
  checked: boolean
  onChange: () => void
  title: ReactNode
  help?: ReactNode
  /** A quiet tag after the title, e.g. "current". */
  note?: ReactNode
  testId?: string
}) {
  return (
    <label
      className={clsx(
        'flex items-start gap-3 p-3 border cursor-pointer rounded-[var(--radius-card)] transition-colors',
        checked ? 'border-[var(--accent)] bg-[var(--accent)]/5' : 'border-[var(--border)] hover:bg-[var(--panel)]',
      )}
    >
      <input type="radio" name={name} checked={checked} onChange={onChange} className="mt-1 accent-[var(--accent)]" data-testid={testId} />
      <span className="space-y-0.5 min-w-0">
        <span className="block text-sm font-medium">
          {title}
          {note && <span className="ml-2 text-xs font-normal text-[var(--text-dim)]">{note}</span>}
        </span>
        {help && <span className="block text-xs text-[var(--text-dim)]">{help}</span>}
      </span>
    </label>
  )
}

/** A setting that is on or off, as a row: what it does, then the switch. */
export function SwitchRow({ title, help, children }: { title: ReactNode; help?: ReactNode; children: ReactNode }) {
  return (
    <div className="flex items-start justify-between gap-4 py-1">
      <div className="min-w-0">
        <div className="text-sm font-medium">{title}</div>
        {help && <div className="text-xs text-[var(--text-dim)]">{help}</div>}
      </div>
      <div className="shrink-0 pt-0.5">{children}</div>
    </div>
  )
}
