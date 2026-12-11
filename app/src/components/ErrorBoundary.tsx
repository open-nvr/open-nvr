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

// A crashing view must never blank the whole app — the shell (nav, header)
// stays alive and the user can retry or navigate away. Mount with
// key={location.pathname} so navigating resets the boundary automatically.

import { Component, type ReactNode } from 'react'
import { CircleAlert, RefreshCw } from 'lucide-react'
import { useTranslation } from '../i18n'
import { isChunkLoadError } from '../lib/staleChunk'

type Props = { children: ReactNode; title?: string }
type State = { error: Error | null }

function TryAgainLabel() {
  const { t } = useTranslation()
  return <>{t('shared.tryAgain')}</>
}

export class ErrorBoundary extends Component<Props, State> {
  state: State = { error: null }

  static getDerivedStateFromError(error: Error): State {
    return { error }
  }

  componentDidCatch(error: Error, info: React.ErrorInfo) {
    console.error('ErrorBoundary caught:', error, info.componentStack)
  }

  // React.lazy caches a rejected import, so clearing the error re-throws the
  // same stale-chunk failure: only a full reload picks up the new build.
  private retry = () => {
    if (isChunkLoadError(this.state.error)) window.location.reload()
    else this.setState({ error: null })
  }

  render() {
    if (!this.state.error) return this.props.children
    const stale = isChunkLoadError(this.state.error)
    return (
      <div className="p-6">
        <div className="max-w-lg mx-auto border border-[color-mix(in_oklab,var(--danger)_45%,var(--border))] bg-[var(--panel-2)]">
          <div className="px-4 py-3 border-b border-[var(--border)] flex items-center gap-2">
            <CircleAlert size={16} className="text-[var(--danger)]" />
            <h3 className="text-sm font-semibold text-[var(--text)]">{this.props.title ?? 'Something went wrong'}</h3>
          </div>
          <div className="p-4 space-y-3">
            <p className="text-sm text-[var(--text-dim)]">
              {stale
                ? 'OpenNVR was updated while this page was open. Reload to load the new version.'
                : 'This view crashed, but the rest of the app is still running. You can retry, or use the sidebar to go somewhere else.'}
            </p>
            <pre className="text-xs text-[var(--danger)] bg-[var(--bg-2)] border border-[var(--border)] p-2 overflow-auto max-h-32">
              {this.state.error.message}
            </pre>
            <button
              className="inline-flex items-center gap-2 px-3 py-1.5 text-sm border border-[var(--border)] bg-[var(--panel)] hover:bg-[var(--panel-2)] text-[var(--text)]"
              onClick={this.retry}
            >
              <RefreshCw size={14} /> <TryAgainLabel />
            </button>
          </div>
        </div>
      </div>
    )
  }
}
