/**
 * Copyright (c) 2026 OpenNVR
 * SPDX-License-Identifier: AGPL-3.0-or-later
 *
 * Access Control → Sign-in & security: how people sign in (password
 * rules, two-step sign-in, one sign-in per account, the site's identity
 * provider over OpenID Connect), the mail server the self-service password
 * reset sends through, and who may administer. Superuser settings; secrets
 * stay write-only.
 */
import { useCallback, useEffect, useState } from 'react'
import { Check, CheckCircle2, Copy, Loader2, Mail, ShieldCheck } from 'lucide-react'
import { apiService } from '../../lib/apiService'
import { extractApiError } from '../../lib/apiError'
import { useSnackbar } from '../../components/Snackbar'
import { useTranslation } from '../../i18n'
import { Badge, Button } from '../../components/ui'
import { Field, FormSection, Input, Select, Textarea } from '../../components/ui/form'
import { Switch } from '../../components/ui/Switch'
import type { MailSettings, OidcSettings } from '../../services/authSettingsService'
import { usePermissions } from '../../hooks/usePermissions'
import { PasswordPolicySection } from './PasswordPolicy'
import { MfaPolicySection } from './MfaPolicySection'
import { SingleSessionSection } from './SingleSessionSection'
import { DelegationSwitch } from './DelegationSwitch'
import { SearchableSections } from '../../components/ui/SearchableSections'
import { SettingsFooter, SettingsPanel, SwitchRow } from './SettingsPanel'

export function AuthenticationSettings() {
  const { t } = useTranslation()
  const { isAdmin, isSuperuser } = usePermissions()
  if (!isAdmin) return <div className="text-sm text-[var(--warn)]">{t('admin.only')}</div>
  return (
    // Six sections in one long page: the search narrows it to the ones that
    // mention what is typed (a setting's name, its help, a field label).
    <SearchableSections
      className="max-w-5xl"
      barClassName="sticky -top-3 z-10 -mx-3 -mt-3 mb-3 border-b border-[var(--border)] bg-[var(--panel)] px-3 py-2"
      placeholder={t('authSettings.search')}
      noMatch={t('authSettings.searchNoMatch')}
      testId="sign-in-security"
    >
      <PasswordPolicySection />
      <MfaPolicySection />
      <SingleSessionSection />
      <OidcSection />
      {/* The system administrator's alone: its password reset link travels
          through this relay (single-superuser plan, D1). */}
      {isSuperuser && <MailSection />}
      <DelegationSwitch />
    </SearchableSections>
  )
}

/** The redirect URI, read-only, with a copy button. */
function CopyField({ value }: { value: string }) {
  const { t } = useTranslation()
  const [copied, setCopied] = useState(false)
  const copy = async () => {
    try {
      await navigator.clipboard.writeText(value)
      setCopied(true)
      window.setTimeout(() => setCopied(false), 1500)
    } catch { /* no clipboard (plain http): the text stays selectable */ }
  }
  return (
    <div className="flex items-stretch gap-2">
      <code className="flex-1 min-w-0 truncate text-xs bg-[var(--bg-2)] border border-[var(--border)] rounded-[var(--radius-input)] px-2.5 py-2 select-all">{value}</code>
      <Button variant="outline" onClick={() => void copy()} aria-label={t('settingsUi.copy')}>
        {copied ? <Check size={14} /> : <Copy size={14} />}
        {copied ? t('settingsUi.copied') : t('settingsUi.copy')}
      </Button>
    </div>
  )
}

type OidcDraft = OidcSettings & { roleMapText: string; superText: string }

const oidcDraft = (data: OidcSettings): OidcDraft => ({
  ...data,
  roleMapText: Object.entries(data.role_map || {}).map(([k, v]) => `${k} = ${v}`).join('\n'),
  superText: (data.superuser_values || []).join(', '),
})

// What Save sends; also what "changed" compares.
const oidcPayload = (d: OidcDraft) => {
  const role_map: Record<string, string> = {}
  d.roleMapText.split('\n').forEach((line) => {
    const [k, ...rest] = line.split('=')
    if (k?.trim() && rest.length) role_map[k.trim()] = rest.join('=').trim()
  })
  return {
    enabled: d.enabled, issuer: d.issuer, client_id: d.client_id, scopes: d.scopes,
    button_label: d.button_label, auto_create: d.auto_create, default_role_id: d.default_role_id,
    role_claim: d.role_claim, role_map,
    superuser_values: d.superText.split(',').map((s) => s.trim()).filter(Boolean),
    allow_local_login: d.allow_local_login,
  }
}

function OidcSection() {
  const { t } = useTranslation()
  const { isSuperuser } = usePermissions()
  const { showError, showSuccess } = useSnackbar()
  const [saved, setSaved] = useState<OidcDraft | null>(null)
  const [cfg, setCfg] = useState<OidcDraft | null>(null)
  const [secret, setSecret] = useState('')
  const [busy, setBusy] = useState(false)
  const [testing, setTesting] = useState(false)
  const [test, setTest] = useState<any>(null)

  const load = useCallback(async () => {
    try {
      const { data } = await apiService.getOidcSettings()
      const d = oidcDraft(data as OidcSettings)
      setSaved(d)
      setCfg(d)
    } catch (e: any) {
      showError(extractApiError(e, t('authSettings.loadFailed')))
    }
  }, [showError, t])
  useEffect(() => { load() }, [load])

  if (!cfg || !saved) return null

  const dirty = !!secret || JSON.stringify(oidcPayload(cfg)) !== JSON.stringify(oidcPayload(saved))
  const set = (patch: Partial<OidcDraft>) => setCfg({ ...cfg, ...patch })

  const save = async () => {
    setBusy(true)
    try {
      const payload: any = oidcPayload(cfg)
      if (secret) payload.client_secret = secret
      const { data } = await apiService.putOidcSettings(payload)
      // Keeps the role list if a server answers without it (older cores did).
      const d = oidcDraft({ ...cfg, ...(data as OidcSettings), roles: data.roles ?? cfg.roles ?? [] })
      setSaved(d)
      setCfg(d)
      setSecret('')
      showSuccess(t('authSettings.saved'))
    } catch (e: any) {
      showError(extractApiError(e, t('authSettings.saveFailed')))
    } finally {
      setBusy(false)
    }
  }

  const runTest = async () => {
    setTesting(true)
    setTest(null)
    try {
      const { data } = await apiService.testOidc(cfg.issuer)
      setTest(data)
    } catch (e: any) {
      showError(extractApiError(e, t('authSettings.oidcTestFailed')))
    } finally {
      setTesting(false)
    }
  }

  const redirectUri = `${window.location.origin}/api/v1/auth/oidc/callback`

  return (
    <SettingsPanel
      title={t('authSettings.oidcTitle')}
      icon={<ShieldCheck size={14} />}
      status={<Badge variant={saved.enabled ? 'success' : 'neutral'}>{saved.enabled ? t('settingsUi.on') : t('settingsUi.off')}</Badge>}
      description={t('authSettings.oidcHelp')}
      testId="oidc-settings"
      footer={(
        <SettingsFooter dirty={dirty} busy={busy} onSave={() => void save()} onDiscard={() => { setCfg(saved); setSecret('') }}>
          <Button variant="outline" disabled={testing || !cfg.issuer} onClick={() => void runTest()}>
            {testing && <Loader2 size={14} className="animate-spin" />}
            {t('authSettings.testProvider')}
          </Button>
        </SettingsFooter>
      )}
    >
      <SwitchRow title={t('authSettings.oidcEnabled')}>
        <Switch checked={cfg.enabled} onChange={(on) => set({ enabled: on })} label={t('authSettings.oidcEnabled')} />
      </SwitchRow>

      <FormSection title={t('authSettings.groupProvider')}>
        <div className="grid grid-cols-1 md:grid-cols-2 gap-3">
          <Field label={t('authSettings.issuer')} className="md:col-span-2">
            <Input placeholder="https://dex.example.com" value={cfg.issuer} onChange={(e) => set({ issuer: e.target.value })} />
          </Field>
          <Field label={t('authSettings.clientId')}>
            <Input value={cfg.client_id} onChange={(e) => set({ client_id: e.target.value })} />
          </Field>
          <Field label={t('authSettings.clientSecret')} hint={cfg.has_client_secret ? t('authSettings.secretKeep') : undefined}>
            <Input type="password" autoComplete="off" value={secret} placeholder={cfg.has_client_secret ? '••••••••' : ''}
              onChange={(e) => setSecret(e.target.value)} />
          </Field>
          <Field label={t('authSettings.scopes')}>
            <Input value={cfg.scopes} onChange={(e) => set({ scopes: e.target.value })} />
          </Field>
          <Field label={t('authSettings.redirectUri')} className="md:col-span-2">
            <CopyField value={redirectUri} />
          </Field>
        </div>
        {test && (
          <div className="text-xs border border-[color-mix(in_oklab,var(--ok)_40%,var(--border))] bg-[color-mix(in_oklab,var(--ok)_8%,transparent)] rounded-[var(--radius-card)] p-3 space-y-2" data-testid="oidc-test-result">
            <div className="flex items-center gap-1.5 font-medium text-[var(--ok)]"><CheckCircle2 size={14} /> {t('authSettings.testOk')}: {test.issuer}</div>
            <dl className="grid grid-cols-[auto_1fr] gap-x-4 gap-y-1">
              <dt className="text-[var(--text-dim)]">PKCE</dt><dd>{test.pkce ? 'S256' : '—'}</dd>
              <dt className="text-[var(--text-dim)]">{t('authSettings.testKeys')}</dt><dd>{test.keys}</dd>
              <dt className="text-[var(--text-dim)]">{t('authSettings.testUserinfo')}</dt><dd>{test.userinfo_endpoint ? t('common.yes') : t('common.no')}</dd>
              {Array.isArray(test.claims_supported) && (
                <><dt className="text-[var(--text-dim)]">{t('authSettings.testClaims')}</dt><dd className="break-words">{test.claims_supported.join(', ')}</dd></>
              )}
            </dl>
          </div>
        )}
      </FormSection>

      <FormSection title={t('authSettings.groupAccounts')}>
        <SwitchRow title={t('authSettings.autoCreate')}>
          <Switch checked={cfg.auto_create} onChange={(on) => set({ auto_create: on })} label={t('authSettings.autoCreate')} />
        </SwitchRow>
        <div className="grid grid-cols-1 md:grid-cols-2 gap-3">
          <Field label={t('authSettings.defaultRole')}>
            <Select value={cfg.default_role_id ?? ''} onChange={(e) => set({ default_role_id: e.target.value ? Number(e.target.value) : null })}>
              <option value="">{t('authSettings.defaultRoleNone')}</option>
              {cfg.roles.map((r) => <option key={r.id} value={r.id}>{r.name}</option>)}
            </Select>
          </Field>
          <Field label={t('authSettings.roleClaim')}>
            <Input value={cfg.role_claim} onChange={(e) => set({ role_claim: e.target.value })} />
          </Field>
          <Field label={t('authSettings.roleMap')} hint={t('authSettings.roleMapHint')} className="md:col-span-2">
            <Textarea className="font-mono" placeholder={'nvr-operators = operator\nnvr-viewers = viewer'}
              value={cfg.roleMapText} onChange={(e) => set({ roleMapText: e.target.value })} />
          </Field>
          <Field label={t('authSettings.superuserValues')} hint={t('authSettings.superuserHint')} className="md:col-span-2">
            {/* Only the system administrator decides who sign-on makes a superuser. */}
            <Input placeholder="nvr-admins" value={cfg.superText} readOnly={!isSuperuser}
              onChange={(e) => set({ superText: e.target.value })} />
          </Field>
        </div>
      </FormSection>

      <FormSection title={t('authSettings.groupLoginPage')}>
        <div className="grid grid-cols-1 md:grid-cols-2 gap-3">
          <Field label={t('authSettings.buttonLabel')}>
            <Input value={cfg.button_label} onChange={(e) => set({ button_label: e.target.value })} />
          </Field>
        </div>
        <SwitchRow title={t('authSettings.allowLocal')} help={t('authSettings.allowLocalHint')}>
          <Switch checked={cfg.allow_local_login} onChange={(on) => set({ allow_local_login: on })} label={t('authSettings.allowLocal')} />
        </SwitchRow>
      </FormSection>
    </SettingsPanel>
  )
}

const mailPayload = (c: MailSettings) => ({
  host: c.host, port: c.port, security: c.security, username: c.username,
  from_address: c.from_address, from_name: c.from_name, site_url: c.site_url,
})

function MailSection() {
  const { t } = useTranslation()
  const { showError, showSuccess } = useSnackbar()
  const [saved, setSaved] = useState<MailSettings | null>(null)
  const [cfg, setCfg] = useState<MailSettings | null>(null)
  const [password, setPassword] = useState('')
  const [testTo, setTestTo] = useState('')
  const [busy, setBusy] = useState(false)
  const [sending, setSending] = useState(false)

  const load = useCallback(async () => {
    try {
      const { data } = await apiService.getMailSettings()
      const d = data as MailSettings
      setSaved(d)
      // An address not saved yet starts as the one this administrator is using now.
      setCfg({ ...d, site_url: d.site_url || window.location.origin })
    } catch (e: any) {
      showError(extractApiError(e, t('authSettings.loadFailed')))
    }
  }, [showError, t])
  useEffect(() => { load() }, [load])

  if (!cfg || !saved) return null

  const dirty = !!password || JSON.stringify(mailPayload(cfg)) !== JSON.stringify(mailPayload(saved))
  const set = (patch: Partial<MailSettings>) => setCfg({ ...cfg, ...patch })

  const save = async () => {
    setBusy(true)
    try {
      const payload: any = mailPayload(cfg)
      if (password) payload.password = password
      const { data } = await apiService.putMailSettings(payload)
      setSaved(data as MailSettings)
      setCfg(data as MailSettings)
      setPassword('')
      showSuccess(t('authSettings.saved'))
    } catch (e: any) {
      showError(extractApiError(e, t('authSettings.saveFailed')))
    } finally {
      setBusy(false)
    }
  }

  const sendTest = async () => {
    setSending(true)
    try {
      await apiService.testMail(testTo)
      showSuccess(t('authSettings.mailTestSent'))
    } catch (e: any) {
      showError(extractApiError(e, t('authSettings.mailTestFailed')))
    } finally {
      setSending(false)
    }
  }

  const testBlocked = !saved.configured ? t('authSettings.testNeedsServer') : dirty ? t('authSettings.testSaveFirst') : null

  return (
    <SettingsPanel
      title={t('authSettings.mailTitle')}
      icon={<Mail size={14} />}
      status={<Badge variant={saved.configured ? 'success' : 'neutral'}>{saved.configured ? t('settingsUi.configured') : t('settingsUi.notSetUp')}</Badge>}
      description={t('authSettings.mailHelp')}
      testId="mail-settings"
      footer={<SettingsFooter dirty={dirty} busy={busy} onSave={() => void save()} onDiscard={() => { setCfg({ ...saved, site_url: saved.site_url || window.location.origin }); setPassword('') }} />}
    >
      <FormSection title={t('authSettings.groupServer')}>
        <div className="grid grid-cols-1 md:grid-cols-4 gap-3">
          <Field label={t('authSettings.smtpHost')} className="md:col-span-2">
            <Input placeholder="smtp.example.com" value={cfg.host} onChange={(e) => set({ host: e.target.value })} />
          </Field>
          <Field label={t('authSettings.smtpPort')}>
            <Input type="number" min={1} max={65535} value={cfg.port} onChange={(e) => set({ port: Number(e.target.value) || 587 })} />
          </Field>
          <Field label={t('authSettings.smtpSecurity')}>
            <Select value={cfg.security} onChange={(e) => set({ security: e.target.value as MailSettings['security'] })}>
              <option value="starttls">STARTTLS (587)</option>
              <option value="tls">TLS (465)</option>
              <option value="none">{t('authSettings.smtpNone')}</option>
            </Select>
          </Field>
          <Field label={t('authSettings.smtpUser')} className="md:col-span-2">
            <Input autoComplete="off" value={cfg.username} onChange={(e) => set({ username: e.target.value })} />
          </Field>
          <Field label={t('authSettings.smtpPassword')} hint={cfg.has_password ? t('authSettings.secretKeep') : undefined} className="md:col-span-2">
            <Input type="password" autoComplete="new-password" value={password} placeholder={cfg.has_password ? '••••••••' : ''} onChange={(e) => setPassword(e.target.value)} />
          </Field>
        </div>
      </FormSection>

      <FormSection title={t('authSettings.groupSender')}>
        <div className="grid grid-cols-1 md:grid-cols-2 gap-3">
          <Field label={t('authSettings.fromAddress')}>
            <Input type="email" placeholder="nvr@example.com" value={cfg.from_address} onChange={(e) => set({ from_address: e.target.value })} />
          </Field>
          <Field label={t('authSettings.fromName')}>
            <Input value={cfg.from_name} onChange={(e) => set({ from_name: e.target.value })} />
          </Field>
          <Field
            label={t('authSettings.siteUrl')}
            hint={t('authSettings.siteUrlHelp')}
            error={saved.configured && !saved.link_origin ? t('authSettings.siteUrlNotSaved') : undefined}
            className="md:col-span-2"
          >
            <Input type="url" placeholder="https://nvr.example.com" value={cfg.site_url} onChange={(e) => set({ site_url: e.target.value })} />
          </Field>
        </div>
      </FormSection>

      <FormSection title={t('authSettings.groupTest')}>
        <div className="flex flex-wrap items-start gap-2">
          <div className="w-full sm:w-72">
            <Input type="email" aria-label={t('authSettings.testTo')} placeholder={t('authSettings.testTo')} value={testTo} onChange={(e) => setTestTo(e.target.value)} />
          </div>
          <Button variant="outline" disabled={sending || !testTo || !!testBlocked} onClick={() => void sendTest()}>
            {sending && <Loader2 size={14} className="animate-spin" />}
            {t('authSettings.sendTest')}
          </Button>
          {testBlocked && <span className="self-center text-xs text-[var(--text-dim)]">{testBlocked}</span>}
        </div>
      </FormSection>
    </SettingsPanel>
  )
}
