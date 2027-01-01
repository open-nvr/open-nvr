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

import React, { createContext, useCallback, useContext, useEffect, useMemo, useState } from 'react'
import { api, setAuthToken as apiSetToken, setDeviceToken } from '../lib/api'
import { apiService } from '../lib/apiService'
import { stopAllSessions } from '../lib/webcamSessions'
import { clearFrames } from '../lib/lastFrame'
import { useTranslation, type Translate } from '../i18n'

type User = {
  id: number
  username: string
  email: string
  role_id: number
  is_superuser: boolean
  mfa_enabled: boolean
  // The site's two-step sign-in policy requires this account to have MFA.
  // Absent from an older server: treat as required.
  mfa_required?: boolean
  auth_provider?: string | null
  // Alarm sounds on this account's dashboard; set by an administrator.
  // Absent from an older server: treat as on.
  alarm_sound_enabled?: boolean
}

type AuthState = {
  user: User | null
  token: string | null
  loading: boolean
  // The start-up check (saved token, first-time setup) is still running.
  // Separate from loading, which a sign-in also sets: a page that waits on
  // it must not take the sign-in form away mid-attempt.
  checking: boolean
  error: string | null
  setupRequired: boolean
  // The pending admin account's username (DEFAULT_ADMIN_USERNAME), from
  // check-setup. The setup form must submit this name, not assume 'admin'.
  setupUsername: string | null
}

type AuthContextType = AuthState & {
  login: (username: string, password: string, code?: string) => Promise<void>
  // A session issued elsewhere (single sign-on): store the pair and load the user.
  loginWithTokens: (data: { access_token: string; refresh_token: string; device_token?: string | null }) => Promise<void>
  // Ends this sign-in on the server too (its tokens stop working), or with
  // everywhere every sign-in of the account; then clears this browser.
  logout: (opts?: { everywhere?: boolean }) => Promise<void>
  register: (username: string, email: string, password: string) => Promise<void>
  refreshUser: () => Promise<void>
  checkSetupStatus: () => Promise<boolean>
}

const AuthContext = createContext<AuthContextType | undefined>(undefined)

const TOKEN_KEY = 'opennvr.token'
const REFRESH_KEY = 'opennvr.refresh_token'

function getErrorPayload(err: any): any {
  const detail = err?.data?.detail
  if (detail && typeof detail === 'object') return detail
  if (err?.data && typeof err.data === 'object') return err.data
  return null
}

function buildErrorMessage(payload: any, fallback: string, t: Translate): string {
  if (payload?.error === 'invalid_credentials' && Number.isInteger(payload?.remaining_attempts)) {
    const remaining = Number(payload.remaining_attempts)
    return t(remaining === 1 ? 'authContext.attemptsRemaining.one' : 'authContext.attemptsRemaining.other', { message: payload.message || fallback, count: remaining })
  }
  return payload?.message || fallback
}

export function AuthProvider({ children }: { children: React.ReactNode }) {
  const { t } = useTranslation()
  // Read the saved token synchronously so the very first render already has
  // it and the /me request can start immediately.
  const [state, setState] = useState<AuthState>(() => {
    const saved = localStorage.getItem(TOKEN_KEY)
    if (saved) apiSetToken(saved)
    return { user: null, token: saved, loading: true, checking: true, error: null, setupRequired: false, setupUsername: null }
  })

  // Bootstrap: check-setup and /me used to run serially, blanking the app for
  // two full round-trips. Fire both concurrently; setup_required still wins.
  useEffect(() => {
    const bootstrap = async () => {
      const saved = localStorage.getItem(TOKEN_KEY)
      const [setupRes, meRes] = await Promise.allSettled([
        apiService.checkSetup(),
        saved ? apiService.me() : Promise.reject(new Error('no token')),
      ])

      if (setupRes.status === 'fulfilled' && setupRes.value.data.setup_required) {
        setState((s) => ({ ...s, setupRequired: true, setupUsername: setupRes.value.data.username ?? null, loading: false, checking: false }))
        return
      }

      if (meRes.status === 'fulfilled') {
        setState((s) => ({ ...s, user: meRes.value.data, loading: false, checking: false }))
      } else {
        setState((s) => ({ ...s, loading: false, checking: false }))
      }
    }
    bootstrap()
  }, [])

  const setToken = useCallback((token: string | null, refreshToken?: string | null) => {
    apiSetToken(token)
    if (token) localStorage.setItem(TOKEN_KEY, token)
    else localStorage.removeItem(TOKEN_KEY)
    if (refreshToken !== undefined) {
      if (refreshToken) localStorage.setItem(REFRESH_KEY, refreshToken)
      else localStorage.removeItem(REFRESH_KEY)
    }
    setState((s) => ({ ...s, token }))
  }, [])

  const loginWithTokens = useCallback(async (data: { access_token: string; refresh_token: string; device_token?: string | null }) => {
    setState((s) => ({ ...s, loading: true, error: null }))
    try {
      setDeviceToken(data.device_token)
      setToken(data.access_token, data.refresh_token)
      const me = await apiService.me()
      setState({ user: me.data, token: data.access_token, loading: false, checking: false, error: null, setupRequired: false, setupUsername: null })
    } catch (e: any) {
      setToken(null, null)
      setState((s) => ({ ...s, loading: false, error: e?.data?.detail || e?.message || t('authContext.signInFailed') }))
      throw e
    }
  }, [setToken, t])

  const login = useCallback(async (username: string, password: string, code?: string) => {
    setState((s) => ({ ...s, loading: true, error: null }))
    try {
      // Prefer JSON login to support MFA
      const { data } = await apiService.loginJson(username, password, code)
      const token = data.access_token
      const refreshToken = data.refresh_token
      // Device-firewall identity for this browser, returned only the first time.
      // Stored separately from the session and kept across logout.
      setDeviceToken(data.device_token)
      setToken(token, refreshToken)
      const me = await apiService.me()
      setState({ user: me.data, token, loading: false, checking: false, error: null, setupRequired: false, setupUsername: null })
    } catch (e: any) {
      const payload = getErrorPayload(e)
      const detail = payload?.message || e?.data?.detail || ''
      
      // Check if first-time setup is required
      if (e?.status === 403 && e?.headers?.['x-setup-required'] === 'true') {
        setState((s) => ({ ...s, loading: false, error: null, setupRequired: true }))
        const setupErr: any = new Error(t('authContext.setupRequired'))
        setupErr.setupRequired = true
        throw setupErr
      }

      if (e?.status === 423 && payload?.error === 'account_locked') {
        const retryAfterSeconds = Math.max(0, Number(payload.retry_after_seconds || 0))
        const lockMessage = payload?.message || t('authContext.accountLocked')
        setState((s) => ({ ...s, loading: false, error: lockMessage }))

        const lockErr: any = new Error(lockMessage)
        lockErr.accountLocked = true
        lockErr.retryAfterSeconds = retryAfterSeconds
        throw lockErr
      }
      
      // If the backend indicates MFA is required/missing, surface a structured error
      if (e?.status === 401 && (String(detail).toLowerCase().includes('mfa') || String(detail).toLowerCase().includes('two'))) {
        setState((s) => ({ ...s, loading: false, error: null }))
        const mfaErr: any = new Error(t('authContext.mfaRequired'))
        mfaErr.mfaRequired = true
        throw mfaErr
      }

      // The password is older than the policy allows (#1253): the server has
      // checked the password and any code, and hands a reset token so the
      // page can send the person to choose a new one.
      if (e?.status === 403 && payload?.error === 'password_expired' && payload?.reset_token) {
        setState((s) => ({ ...s, loading: false, error: null }))
        const expiredErr: any = new Error(payload?.message || t('authContext.passwordExpired'))
        expiredErr.passwordExpired = true
        expiredErr.resetToken = String(payload.reset_token)
        throw expiredErr
      }

      // Single sign-in ("ask"): the page offers to sign the other session out.
      if (e?.status === 409 && payload?.error === 'session_conflict') {
        setState((s) => ({ ...s, loading: false, error: null }))
        throw e
      }

      const message = buildErrorMessage(payload, detail || e?.message || t('authContext.loginFailed'), t)
      setState((s) => ({ ...s, loading: false, error: message }))
      throw e
    }
  }, [setToken, t])

  const register = useCallback(async (username: string, email: string, password: string) => {
    setState((s) => ({ ...s, loading: true, error: null }))
    try {
      await apiService.register(username, email, password)
      // Auto-login after registration
      await login(username, password)
    } catch (e: any) {
      const message = e?.data?.detail || e?.message || t('authContext.registrationFailed')
      setState((s) => ({ ...s, loading: false, error: message }))
    }
  }, [login, t])

  const logout = useCallback(async (opts?: { everywhere?: boolean }) => {
    // Tell the server first, while this browser still holds the tokens, so
    // the sign-in ends there and not just here. Never wait long: signing out
    // must work with the server unreachable.
    if (localStorage.getItem(TOKEN_KEY)) {
      const told = apiService.logout(opts?.everywhere ? { everywhere: true } : undefined).catch(() => undefined)
      await Promise.race([told, new Promise((resolve) => setTimeout(resolve, 2000))])
    }
    // A webcam this tab is publishing stops with the session that started it.
    stopAllSessions()
    clearFrames()
    setToken(null, null)
    setState({ user: null, token: null, loading: false, checking: false, error: null, setupRequired: false, setupUsername: null })
  }, [setToken])

  const refreshUser = useCallback(async () => {
    if (!state.token) return
    try {
      const me = await apiService.me()
      setState((s) => ({ ...s, user: me.data }))
    } catch (e) {
      // token invalid
      logout()
    }
  }, [state.token, logout])

  const checkSetupStatus = useCallback(async () => {
    try {
      const { data } = await apiService.checkSetup()
      setState((s) => ({ ...s, setupRequired: data.setup_required, setupUsername: data.username ?? null }))
      return data.setup_required
    } catch (e) {
      return false
    }
  }, [])

  const value = useMemo<AuthContextType>(() => ({ ...state, login, loginWithTokens, logout, register, refreshUser, checkSetupStatus }), [state, login, loginWithTokens, logout, register, refreshUser, checkSetupStatus])

  return <AuthContext.Provider value={value}>{children}</AuthContext.Provider>
}

export function useAuth() {
  const ctx = useContext(AuthContext)
  if (!ctx) throw new Error('useAuth must be used within AuthProvider')
  return ctx
}
