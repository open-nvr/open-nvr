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
import { useNavigate } from 'react-router-dom'
import { toDataURL } from 'qrcode'
import { apiService } from '../lib/apiService'
import { useAuth } from '../auth/AuthContext'
import { rich, useTranslation } from '../i18n'
import { RecoveryCodesPanel } from '../components/RecoveryCodesPanel'

export function MFASetup() {
  const { t } = useTranslation()
  const { user, refreshUser, logout } = useAuth()
  const [otpauthUrl, setOtpauthUrl] = useState<string>('')
  const [secret, setSecret] = useState<string>('')
  const [code, setCode] = useState('')
  const [error, setError] = useState<string | null>(null)
  const [loading, setLoading] = useState(true)
  const canvasRef = useRef<HTMLCanvasElement>(null)
  const [qrDataUrl, setQrDataUrl] = useState<string>('')
  const [recoveryCodes, setRecoveryCodes] = useState<string[] | null>(null)
  const navigate = useNavigate()
  // Read through a ref so a language change does not start enrolment again.
  const tRef = useRef(t)
  tRef.current = t

  useEffect(() => {
    let mounted = true
    // If user already has MFA enabled, go home
    if (user?.mfa_enabled) {
      navigate('/')
      return
    }
    ;(async () => {
      try {
        setLoading(true)
        const { data } = await apiService.mfaSetup('json')
        if (!mounted) return
        setOtpauthUrl(data.otpauth_url)
        setSecret(data.secret)
        if (data.otpauth_url) {
          const url = await toDataURL(data.otpauth_url, { width: 220, margin: 2, color: { dark: '#000000', light: '#ffffff' } })
          if (!mounted) return
          setQrDataUrl(url)
        } else {
          setError(tRef.current('mFASetup.missingUrl'))
        }
      } catch (e: any) {
        setError(e?.data?.detail || e?.message || tRef.current('mFASetup.startFailed'))
      } finally {
        setLoading(false)
      }
    })()
    return () => { mounted = false }
  }, [user, navigate])

  const onVerify = async (e: React.FormEvent) => {
    e.preventDefault()
    setError(null)
    try {
      const { data } = await apiService.mfaVerify(code)
      // Refreshing the account flips mfa_enabled and the app replaces this
      // screen, so show the one-time recovery codes first.
      if (data?.recovery_codes?.length) {
        setRecoveryCodes(data.recovery_codes)
        return
      }
      await refreshUser()
      navigate('/')
    } catch (e: any) {
      setError(e?.data?.detail || e?.message || t('mFASetup.invalidCode'))
    }
  }

  return (
    <div className="min-h-screen grid place-items-center bg-[var(--bg)] text-[var(--text)] p-4">
      <div className="w-full max-w-lg bg-[var(--panel)] border border-[var(--border)] p-4">
        <div className="flex items-start justify-between gap-3 mb-1">
          <h1 className="text-lg font-semibold">{t('mfa.setup')}</h1>
          {/* This screen replaces every page, so it is the only way back to the
              login page. Hidden while the one-time recovery codes are shown. */}
          {!recoveryCodes && (
            <button type="button" onClick={() => { void logout().then(() => navigate('/login', { replace: true })) }} className="shrink-0 text-sm text-[var(--text-dim)] hover:text-[var(--text)] underline">
              {t('header.logout')}
            </button>
          )}
        </div>
        <p className="text-sm text-[var(--text-dim)] mb-3">{t('mFASetup.intro')}</p>
        {recoveryCodes ? (
          <RecoveryCodesPanel
            codes={recoveryCodes}
            username={user?.username}
            doneLabel={t('recoveryCodes.continue')}
            onDone={async () => { await refreshUser(); navigate('/') }}
          />
        ) : loading ? (
          <div className="text-sm">{t('common.loading')}</div>
        ) : (
          <div className="grid grid-cols-1 md:grid-cols-2 gap-4 items-start">
            <div className="flex flex-col items-center gap-2">
              {qrDataUrl ? (
                <img src={qrDataUrl} alt={t('mFASetup.qrAlt')} className="bg-white p-2" width={220} height={220} />
              ) : (
                <div className="w-[220px] h-[220px] grid place-items-center bg-white text-black text-xs">{t('mFASetup.generatingQr')}</div>
              )}
              <div className="text-xs text-[var(--text-dim)] break-all">
                {rich(t('mFASetup.secret'), { secret: () => <span className="text-[var(--text)]">{secret}</span> })}
              </div>
            </div>
            <form onSubmit={onVerify} className="space-y-2">
              {error && <div className="text-sm text-[var(--danger)]">{error}</div>}
              <label className="block text-sm">
                <span className="block mb-1">{t('mfa.code')}</span>
                <input className="w-full bg-[var(--panel-2)] border border-[var(--border)] px-2 py-1" value={code} onChange={(e) => setCode(e.target.value)} minLength={6} maxLength={8} required />
              </label>
              <button className="px-3 py-2 bg-[var(--accent)]/90 text-white">{t('mfa.verifyContinue')}</button>
              <p className="text-[10px] text-[var(--text-dim)]">{t('mFASetup.lostDevice')}</p>
            </form>
          </div>
        )}
      </div>
    </div>
  )
}
