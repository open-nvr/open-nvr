/**
 * Copyright (c) 2026 OpenNVR
 * This file is part of OpenNVR.
 *
 * OpenNVR is free software: you can redistribute it and/or modify
 * it under the terms of the GNU Affero General Public License as published by
 * the Free Software Foundation, either version 3 of the License, or
 * (at your option) any later version.
 *
 * OpenNVR is distributed in the hope that it will be useful,
 * but WITHOUT ANY WARRANTY; without even the implied warranty of
 * MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
 * GNU General Public License for more details.
 *
 * You should have received a copy of the GNU Affero General Public License
 * along with OpenNVR.  If not, see <https://www.gnu.org/licenses/>.
 */

import { useEffect, useRef, useState } from 'react'
import { useLocation, useNavigate, useSearchParams } from 'react-router-dom'
import {
  AlertCircle, AlertTriangle, CheckCircle2, Clock, Eye, EyeOff, KeyRound, Loader2, Lock, LogIn, Mail, UserRound,
} from 'lucide-react'
import { useAuth } from '../auth/AuthContext'
import { apiService } from '../lib/apiService'
import { extractApiError } from '../lib/apiError'
import { useTranslation } from '../i18n'
import { SessionConflict, sessionConflictOf, type SessionConflictInfo } from '../components/SessionConflict'
import { SESSION_ENDED_KEY } from '../lib/api'
import { AuthAlert, AuthLayout, authButton, authFieldIcon, authInput, authLabel, authLink } from '../components/AuthLayout'

export function Login() {
  const { t } = useTranslation()
  const { login, loginWithTokens, loading, error, setupRequired } = useAuth()
  const [username, setUsername] = useState('')
  const [password, setPassword] = useState('')
  const [showPassword, setShowPassword] = useState(false)
  const [msg, setMsg] = useState<string | null>(null)
  const [retryAfterSeconds, setRetryAfterSeconds] = useState(0)
  const navigate = useNavigate()
  const location = useLocation()
  const [params, setParams] = useSearchParams()
  // Ways in besides a password, as the server offers them.
  const [options, setOptions] = useState<{ email_reset: boolean; oidc: { enabled: boolean; label: string; allow_local_login: boolean } } | null>(null)
  const [showLocal, setShowLocal] = useState(false)
  const [ssoBusy, setSsoBusy] = useState(false)
  const [ssoError, setSsoError] = useState<string | null>(null)
  const [conflict, setConflict] = useState<SessionConflictInfo | null>(null)
  // Signed out because this account signed in somewhere else (single sign-in).
  const [replaced] = useState(() => {
    try {
      const why = sessionStorage.getItem(SESSION_ENDED_KEY)
      sessionStorage.removeItem(SESSION_ENDED_KEY)
      return why === 'replaced'
    } catch { return false }
  })

  useEffect(() => {
    apiService.recoveryOptions().then((r) => setOptions(r.data)).catch(() => setOptions(null))
    const state: any = location.state
    if (state?.message) setMsg(String(state.message))
  }, [location.state])

  // Back from the identity provider: a one-time code to swap for a session,
  // or the reason it did not work.
  useEffect(() => {
    const code = params.get('sso')
    const err = params.get('sso_error')
    if (err) {
      setSsoError(err)
      setParams({}, { replace: true })
      return
    }
    if (!code) return
    setParams({}, { replace: true })
    setSsoBusy(true)
    apiService.oidcExchange(code)
      .then(({ data }) => loginWithTokens(data))
      .then(() => navigate('/', { replace: true }))
      .catch((e: any) => {
        const c = sessionConflictOf(e)
        if (c) setConflict(c)
        else setSsoError(extractApiError(e, t('login.ssoFailed')))
      })
      .finally(() => setSsoBusy(false))
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [])

  const formatRetryTime = (seconds: number) => {
    if (seconds <= 0) return '0s'
    const mins = Math.floor(seconds / 60)
    const secs = seconds % 60
    if (mins > 0 && secs > 0) return `${mins}m ${secs}s`
    if (mins > 0) return `${mins}m`
    return `${secs}s`
  }

  // Redirect to setup if required
  useEffect(() => {
    if (setupRequired) {
      navigate('/first-time-setup', { replace: true })
    }
  }, [setupRequired, navigate])

  useEffect(() => {
    if (retryAfterSeconds <= 0) return
    const timer = window.setInterval(() => {
      setRetryAfterSeconds((prev) => (prev > 0 ? prev - 1 : 0))
    }, 1000)
    return () => window.clearInterval(timer)
  }, [retryAfterSeconds])

  const onSubmit = async (e: React.FormEvent) => {
    e.preventDefault()
    if (retryAfterSeconds > 0) return
    setMsg(null)
    try {
      await login(username, password)
      setRetryAfterSeconds(0)
      navigate('/')
    } catch (e: any) {
      if (e?.setupRequired) {
        navigate('/first-time-setup', { replace: true })
        return
      }
      if (e?.accountLocked) {
        setRetryAfterSeconds(Math.max(0, Number(e?.retryAfterSeconds || 0)))
        return
      }
      if (e?.passwordExpired) {
        navigate(`/reset-password?expired=1&token=${encodeURIComponent(e.resetToken)}`, { replace: true })
        return
      }
      if (e?.mfaRequired) {
        navigate('/mfa-verify', { state: { username, password } })
        return
      }
      const c = sessionConflictOf(e)
      if (c) {
        setConflict(c)
        return
      }
      // other errors handled in context
    }
  }

  const locked = retryAfterSeconds > 0
  const sso = options?.oidc?.enabled ? options.oidc : null
  const localAllowed = !sso || sso.allow_local_login || showLocal

  if (conflict) {
    return (
      <AuthLayout>
        <SessionConflict conflict={conflict} onCancel={() => setConflict(null)} />
      </AuthLayout>
    )
  }

  return (
    <AuthLayout>
      <form onSubmit={onSubmit} className="space-y-5">
          {replaced && <AuthAlert tone="info" icon={<AlertTriangle size={16} />}>{t('session.replacedNotice')}</AuthAlert>}
          {ssoError && <AuthAlert tone="error" icon={<AlertCircle size={16} />}>{ssoError}</AuthAlert>}
          {sso && (
            <div className="space-y-3">
              <a
                href={`/api/v1/auth/oidc/start`}
                className={authButton}
                aria-disabled={ssoBusy}
                onClick={(e) => { if (ssoBusy) e.preventDefault() }}
              >
                {ssoBusy ? <Loader2 size={16} className="animate-spin" /> : <LogIn size={16} />}
                {ssoBusy ? t('login.ssoSigningIn') : `${t('login.ssoContinue')} ${sso.label}`}
              </a>
              {!sso.allow_local_login && !showLocal ? (
                <div className="text-center text-xs">
                  <button type="button" className={authLink} onClick={() => setShowLocal(true)}>{t('login.adminSignIn')}</button>
                </div>
              ) : (
                <div className="flex items-center gap-3 text-xs text-[var(--text-dim)]">
                  <span className="h-px flex-1 bg-[#2a3a4f]" />{t('login.orPassword')}<span className="h-px flex-1 bg-[#2a3a4f]" />
                </div>
              )}
            </div>
          )}
          {localAllowed && (<>
          {setupRequired && (
            <AuthAlert tone="warn" icon={<AlertTriangle size={16} />}>{t('login.setupRequired')}</AuthAlert>
          )}
          {locked && (
            <AuthAlert tone="warn" icon={<Clock size={16} />}>
              {t('login.tooManyAttempts')} {formatRetryTime(retryAfterSeconds)}.
            </AuthAlert>
          )}
          {error && <AuthAlert tone="error" icon={<AlertCircle size={16} />}>{error}</AuthAlert>}
          {msg && <AuthAlert tone="ok" icon={<CheckCircle2 size={16} />}>{msg}</AuthAlert>}

          <div className="space-y-1.5">
            <label htmlFor="login-username" className={authLabel}>
              {t('login.username')}
            </label>
            <div className="relative">
              <UserRound size={16} className={authFieldIcon} />
              <input
                id="login-username"
                className={authInput}
                value={username}
                onChange={(e) => setUsername(e.target.value)}
                placeholder="admin" // i18n-ignore
                autoComplete="username"
                autoFocus
                required
              />
            </div>
          </div>

          <div className="space-y-1.5">
            <div className="flex items-center justify-between">
              <label htmlFor="login-password" className={authLabel}>
                {t('login.password')}
              </label>
              <ForgotPassword emailReset={!!options?.email_reset} />
            </div>
            <div className="relative">
              <Lock size={16} className={authFieldIcon} />
              <input
                id="login-password"
                type={showPassword ? 'text' : 'password'}
                className={`${authInput} pr-11`}
                value={password}
                onChange={(e) => setPassword(e.target.value)}
                autoComplete="current-password"
                required
              />
              <button
                type="button"
                onClick={() => setShowPassword((v) => !v)}
                className="absolute right-1.5 top-1/2 grid h-8 w-8 -translate-y-1/2 place-items-center text-[var(--text-dim)] hover:bg-white/5 hover:text-[var(--text)]"
                aria-label={showPassword ? t('login.hidePassword') : t('login.showPassword')}
                title={showPassword ? t('login.hidePassword') : t('login.showPassword')}
              >
                {showPassword ? <EyeOff size={16} /> : <Eye size={16} />}
              </button>
            </div>
          </div>

          <button
            type="submit"
            disabled={loading || locked}
            className={authButton}
          >
            {loading && <Loader2 size={16} className="animate-spin" />}
            {loading
              ? t('login.signingIn')
              : locked
                ? `${t('login.tryAgainIn')} ${formatRetryTime(retryAfterSeconds)}`
                : t('login.signIn')}
          </button>
          </>)}
      </form>
    </AuthLayout>
  )
}

/** "Forgot password?" as a popover anchored to the link.
 *
 *  There is no self-service reset — no mail server to send a link
 *  through — so the honest answer is who can help. It floats rather than
 *  pushing the form down, opens on click only (a hover card that appears
 *  as the pointer crosses the form is a distraction), and closes on
 *  "Got it", Escape or a click outside. */
function ForgotPassword({ emailReset }: { emailReset: boolean }) {
  const { t } = useTranslation()
  const [open, setOpen] = useState(false)
  const [email, setEmail] = useState('')
  const [sending, setSending] = useState(false)
  const [sent, setSent] = useState(false)
  const ref = useRef<HTMLDivElement>(null)

  const send = async () => {
    if (!email) return
    setSending(true)
    try {
      await apiService.forgotPassword(email)
      setSent(true)
    } catch {
      setSent(true)                 // the server answers the same way for every address; so do we
    } finally {
      setSending(false)
    }
  }

  useEffect(() => {
    if (!open) return
    const onDown = (e: MouseEvent) => {
      if (!ref.current?.contains(e.target as Node)) setOpen(false)
    }
    const onKey = (e: KeyboardEvent) => { if (e.key === 'Escape') setOpen(false) }
    document.addEventListener('mousedown', onDown)
    document.addEventListener('keydown', onKey)
    return () => {
      document.removeEventListener('mousedown', onDown)
      document.removeEventListener('keydown', onKey)
    }
  }, [open])

  return (
    <div ref={ref} className="relative">
      <button
        type="button"
        onClick={() => setOpen((v) => !v)}
        aria-expanded={open}
        aria-controls="forgot-password-help"
        className={`text-xs ${authLink}`}
      >
        {t('login.forgot')}
      </button>
      {open && (
        <div
          id="forgot-password-help"
          role="dialog"
          aria-label={t('login.forgotTitle')}
          className="absolute right-0 top-full z-20 mt-2 w-72 border border-[#2a3a4f] bg-[#111a27] p-4 shadow-2xl"
        >
          {/* The arrow: a rotated square sharing the card's border. */}
          <span
            aria-hidden
            className="absolute -top-1.5 right-6 h-3 w-3 rotate-45 border-l border-t border-[#2a3a4f] bg-[#111a27]"
          />
          <div className="flex gap-3">
            <span className="grid h-8 w-8 shrink-0 place-items-center bg-[#5eb3f6]/15 text-[#5eb3f6]">
              <KeyRound size={16} />
            </span>
            <div className="space-y-1 flex-1">
              <div className="text-sm font-semibold text-[var(--text)]">{t('login.forgotTitle')}</div>
              <p className="text-xs leading-relaxed text-[var(--text-dim)]">
                {emailReset ? (sent ? t('login.forgotSent') : t('login.forgotEmailHelp')) : t('login.forgotHelp')}
              </p>
              {emailReset && !sent && (
                <div className="relative mt-2">
                  <Mail size={14} className="pointer-events-none absolute left-2.5 top-1/2 -translate-y-1/2 text-[var(--text-dim)]" />
                  <input
                    type="email"
                    value={email}
                    onChange={(e) => setEmail(e.target.value)}
                    placeholder={t('login.forgotEmailLabel')}
                    autoFocus
                    className="h-9 w-full border border-[#2a3a4f] bg-[#0d141d] pl-8 pr-2 text-xs text-[var(--text)] focus:outline-none focus:ring-1 focus:ring-[#5eb3f6]"
                    onKeyDown={(e) => { if (e.key === 'Enter') { e.preventDefault(); send() } }}
                  />
                </div>
              )}
            </div>
          </div>
          <div className="mt-3 flex justify-end gap-2">
            {emailReset && !sent && (
              <button type="button" onClick={send} disabled={sending || !email}
                className="px-2.5 py-1 text-xs font-medium bg-[var(--accent)] text-white disabled:opacity-50">
                {sending ? t('login.forgotSending') : t('login.forgotSend')}
              </button>
            )}
            <button
              type="button"
              onClick={() => setOpen(false)}
              autoFocus={!emailReset || sent}
              className="px-2.5 py-1 text-xs font-medium text-[#5eb3f6] hover:bg-white/5"
            >
              {t('login.forgotOk')}
            </button>
          </div>
        </div>
      )}
    </div>
  )
}
