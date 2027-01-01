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

import { useEffect, useState } from 'react'
import { apiService } from '../../../lib/apiService'
import { usePermissions } from '../../../hooks/usePermissions'
import { Plus, Trash2, Grid, LayoutGrid, Eye, EyeOff } from 'lucide-react'
import { Modal } from '../../../components/Modal'
import { firstAvailableLayoutId, PREDEFINED_LAYOUTS } from '../../../lib/liveLayouts'
import { useTranslation, type Translate } from '../../../i18n'

interface WindowDivisionSettings {
  layouts_enabled: Record<string, boolean>
  custom_layouts: Array<{
    id: string
    name: string
    description?: string
    enabled: boolean
    grid_columns: number
    grid_rows: number
    tiles: Array<{ row: number; col: number; rowSpan: number; colSpan: number }>
  }>
  default_layout: string
}

const defaultSettings: WindowDivisionSettings = {
  layouts_enabled: {
    '1x1': true,
    '2x2': true,
    '3x3': true,
    '4x4': true,
    '1+5': true,
    '1+7': true,
    '2+8': true,
    '1+12': true,
    '4+9': true,
    '1+1+10': true,
  },
  custom_layouts: [],
  default_layout: '2x2',
}

export function WindowSettings() {
  const { t } = useTranslation()
  // One layout for the whole site: changing it needs settings.manage (RBAC P3).
  const canSave = usePermissions().hasPermission('settings.manage')
  const [loading, setLoading] = useState(true)
  const [saving, setSaving] = useState(false)
  const [settings, setSettings] = useState<WindowDivisionSettings>(defaultSettings)
  const [error, setError] = useState<string | null>(null)
  const [notice, setNotice] = useState<string | null>(null)

  // Custom layout editor state
  const [showEditor, setShowEditor] = useState(false)
  const [editingLayout, setEditingLayout] = useState<WindowDivisionSettings['custom_layouts'][0] | null>(null)

  useEffect(() => {
    let mounted = true
    ;(async () => {
      setLoading(true)
      try {
        const { data } = await apiService.getWindowSettings()
        if (!mounted) return
        // Merge with defaults in case new layouts are added. Guard against a
        // null/empty body so a transient read never crashes the whole page.
        const safe = data ?? {}
        setSettings({
          ...defaultSettings,
          ...safe,
          layouts_enabled: {
            ...defaultSettings.layouts_enabled,
            ...(safe.layouts_enabled ?? {}),
          },
        })
      } catch (e: any) {
        setError(e?.data?.detail || e?.message || t('windowSettings.loadFailed'))
      } finally {
        setLoading(false)
      }
    })()
    return () => { mounted = false }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [])

  const onSave = async () => {
    setSaving(true)
    setError(null)
    try {
      await apiService.updateWindowSettings(settings)
      setNotice(t('windowSettings.saved'))
      setTimeout(() => setNotice(null), 3000)
    } catch (e: any) {
      setError(e?.data?.detail || e?.message || t('windowSettings.saveFailed'))
    } finally {
      setSaving(false)
    }
  }

  const toggleLayout = (id: string) => {
    setSettings(prev => {
      const enabling = prev.layouts_enabled[id] === false
      const layouts_enabled = { ...prev.layouts_enabled, [id]: enabling }
      const next = { ...prev, layouts_enabled }
      if (!enabling && prev.default_layout === id) {
        const nextDefault = firstAvailableLayoutId(next)
        // Keep at least one enabled layout as the default.
        if (!nextDefault) return prev
        return { ...next, default_layout: nextDefault }
      }
      return next
    })
  }

  const setDefaultLayout = (id: string) => {
    setSettings(prev => ({ ...prev, default_layout: id }))
  }

  const deleteCustomLayout = (id: string) => {
    setSettings(prev => ({
      ...prev,
      custom_layouts: prev.custom_layouts.filter(l => l.id !== id),
    }))
  }

  const openEditor = (layout?: WindowDivisionSettings['custom_layouts'][0]) => {
    if (layout) {
      setEditingLayout({ ...layout })
    } else {
      setEditingLayout({
        id: `custom-${Date.now()}`,
        name: t('windowSettings.newLayoutName'),
        description: '',
        enabled: true,
        grid_columns: 4,
        grid_rows: 4,
        tiles: [],
      })
    }
    setShowEditor(true)
  }

  const saveCustomLayout = (layout: WindowDivisionSettings['custom_layouts'][0]) => {
    setSettings(prev => {
      const existing = prev.custom_layouts.findIndex(l => l.id === layout.id)
      if (existing >= 0) {
        const updated = [...prev.custom_layouts]
        updated[existing] = layout
        return { ...prev, custom_layouts: updated }
      }
      return { ...prev, custom_layouts: [...prev.custom_layouts, layout] }
    })
    setShowEditor(false)
    setEditingLayout(null)
  }

  if (loading) return <div className="text-sm text-[var(--text-dim)]">{t('common.loading')}</div>

  const allLayouts = Object.keys(PREDEFINED_LAYOUTS)

  return (
    <div className="space-y-6">
      <h2 className="text-base font-semibold flex items-center gap-2">
        <LayoutGrid size={18} />
        {t('windowSettings.title')}
      </h2>

      {error && <div className="text-sm text-[var(--danger)] bg-[color-mix(in_oklab,var(--danger)_14%,transparent)] border border-[color-mix(in_oklab,var(--danger)_45%,var(--border))] p-2">{error}</div>}
      {notice && <div className="text-sm text-[var(--ok)] bg-[color-mix(in_oklab,var(--ok)_14%,transparent)] border border-[color-mix(in_oklab,var(--ok)_45%,var(--border))] p-2">{notice}</div>}

      {/* Predefined Layouts */}
      <section className="space-y-3">
        <h3 className="text-sm font-medium text-[var(--text-dim)]">{t('windowSettings.predefined')}</h3>
        <div className="grid grid-cols-2 lg:grid-cols-3 xl:grid-cols-4 gap-3">
          {allLayouts.map(id => {
            const layout = PREDEFINED_LAYOUTS[id]
            const enabled = settings.layouts_enabled[id] ?? true
            const isDefault = settings.default_layout === id

            return (
              <div
                key={id}
                className={`relative border p-3 ${enabled ? 'border-[var(--border)] bg-[var(--panel-2)]' : 'border-[var(--border)] bg-[var(--bg-2)] opacity-60'}`}
              >
                {/* Preview Grid */}
                <div
                  className="aspect-video bg-[var(--bg)] mb-2 relative"
                  style={{
                    display: 'grid',
                    gridTemplateColumns: `repeat(${layout.gridCols}, 1fr)`,
                    gridTemplateRows: `repeat(${layout.gridRows}, 1fr)`,
                    gap: '2px',
                    padding: '4px',
                  }}
                >
                  {layout.tiles.map((tile, i) => (
                    <div
                      key={i}
                      className="bg-[var(--accent)]/30 border border-[var(--accent)]/50"
                      style={{
                        gridRow: `${tile.row + 1} / span ${tile.rowSpan}`,
                        gridColumn: `${tile.col + 1} / span ${tile.colSpan}`,
                      }}
                    />
                  ))}
                </div>

                <div className="flex items-center justify-between">
                  <div>
                    <div className="text-sm font-medium">{layout.name}</div>
                    <div className="text-xs text-[var(--text-dim)]">{layout.description ? t(layout.description) : layout.description}</div>
                  </div>
                </div>

                <div className="mt-2 flex items-center gap-2">
                  <button
                    className={`px-2 py-1 text-xs border ${enabled ? 'border-[var(--ok)] bg-[color-mix(in_oklab,var(--ok)_14%,transparent)] text-[var(--ok)]' : 'border-[var(--border)] bg-[var(--panel-2)] text-[var(--text-dim)]'}`}
                    onClick={() => toggleLayout(id)}
                    title={enabled ? t('common.disable') : t('common.enable')}
                  >
                    {enabled ? <Eye size={12} className="inline mr-1" /> : <EyeOff size={12} className="inline mr-1" />}
                    {enabled ? t('common.enabled') : t('common.disabled')}
                  </button>
                  <button
                    className={`px-2 py-1 text-xs border ${isDefault ? 'border-[var(--accent)] bg-[var(--accent)]/20 text-[var(--accent)]' : 'border-[var(--border)] bg-[var(--panel-2)] text-[var(--text-dim)]'}`}
                    onClick={() => setDefaultLayout(id)}
                    disabled={!enabled}
                    title={t('windowSettings.setAsDefault')}
                  >
                    {isDefault ? t('windowSettings.isDefault') : t('windowSettings.setDefault')}
                  </button>
                </div>
              </div>
            )
          })}
        </div>
      </section>

      {/* Custom Layouts */}
      <section className="space-y-3">
        <div className="flex items-center justify-between">
          <h3 className="text-sm font-medium text-[var(--text-dim)]">{t('windowSettings.custom')}</h3>
          <button
            className="px-3 py-1.5 text-xs border border-[var(--accent)] bg-[var(--accent)]/10 text-[var(--accent)] inline-flex items-center gap-1"
            onClick={() => openEditor()}
          >
            <Plus size={14} /> {t('windowSettings.addCustom')}
          </button>
        </div>

        {settings.custom_layouts.length === 0 ? (
          <div className="text-sm text-[var(--text-dim)] bg-[var(--bg-2)] border border-[var(--border)] p-4 text-center">
            {t('windowSettings.noCustom')}
          </div>
        ) : (
          <div className="grid grid-cols-2 lg:grid-cols-3 xl:grid-cols-4 gap-3">
            {settings.custom_layouts.map(layout => {
              const isDefault = settings.default_layout === layout.id

              return (
                <div
                  key={layout.id}
                  className={`relative border p-3 ${layout.enabled ? 'border-[var(--border)] bg-[var(--panel-2)]' : 'border-[var(--border)] bg-[var(--bg-2)] opacity-60'}`}
                >
                  {/* Preview Grid */}
                  <div
                    className="aspect-video bg-[var(--bg)] mb-2 relative"
                    style={{
                      display: 'grid',
                      gridTemplateColumns: `repeat(${layout.grid_columns}, 1fr)`,
                      gridTemplateRows: `repeat(${layout.grid_rows}, 1fr)`,
                      gap: '2px',
                      padding: '4px',
                    }}
                  >
                    {layout.tiles.map((tile, i) => (
                      <div
                        key={i}
                        className="bg-[color-mix(in_oklab,var(--accent)_14%,transparent)] border border-[color-mix(in_oklab,var(--accent)_45%,var(--border))]"
                        style={{
                          gridRow: `${tile.row + 1} / span ${tile.rowSpan}`,
                          gridColumn: `${tile.col + 1} / span ${tile.colSpan}`,
                        }}
                      />
                    ))}
                  </div>

                  <div className="flex items-center justify-between">
                    <div>
                      <div className="text-sm font-medium">{layout.name}</div>
                      <div className="text-xs text-[var(--text-dim)]">{layout.description || t('windowSettings.customFallback')}</div>
                    </div>
                  </div>

                  <div className="mt-2 flex items-center gap-2 flex-wrap">
                    <button
                      className="px-2 py-1 text-xs border border-[var(--border)] bg-[var(--panel-2)]"
                      onClick={() => openEditor(layout)}
                    >
                      {t('common.edit')}
                    </button>
                    <button
                      className={`px-2 py-1 text-xs border ${isDefault ? 'border-[var(--accent)] bg-[var(--accent)]/20 text-[var(--accent)]' : 'border-[var(--border)] bg-[var(--panel-2)]'}`}
                      onClick={() => setDefaultLayout(layout.id)}
                      disabled={!layout.enabled}
                    >
                      {isDefault ? t('windowSettings.isDefault') : t('windowSettings.setDefault')}
                    </button>
                    <button
                      className="px-2 py-1 text-xs border border-[var(--danger)] bg-[color-mix(in_oklab,var(--danger)_14%,transparent)] text-[var(--danger)]"
                      onClick={() => deleteCustomLayout(layout.id)}
                    >
                      <Trash2 size={12} />
                    </button>
                  </div>
                </div>
              )
            })}
          </div>
        )}
      </section>

      {/* Save Button */}
      <div className="flex justify-end pt-4 border-t border-[var(--border)]">
        <button
          disabled={saving || !canSave}
          title={canSave ? undefined : t('windowSettings.needsPermission')}
          onClick={onSave}
          className="px-4 py-2 bg-[var(--accent)] text-white disabled:opacity-50"
        >
          {saving ? t('common.saving') : t('windowSettings.saveSettings')}
        </button>
      </div>

      {/* Custom Layout Editor Modal */}
      {showEditor && editingLayout && (
        <CustomLayoutEditor
          layout={editingLayout}
          onSave={saveCustomLayout}
          onCancel={() => { setShowEditor(false); setEditingLayout(null) }}
        />
      )}
    </div>
  )
}


type CustomLayout = WindowDivisionSettings['custom_layouts'][0]
type Tile = CustomLayout['tiles'][0]

const MAX_GRID = 8

/** A whole number from a number input, kept within [min, max]; `fallback` when the box is empty. */
function clampInt(raw: string, min: number, max: number, fallback: number): number {
  const n = parseInt(raw, 10)
  if (Number.isNaN(n)) return fallback
  return Math.min(max, Math.max(min, n))
}

/** The (row, col) cells a tile covers. */
function cellsOf(t: Tile): Array<[number, number]> {
  const out: Array<[number, number]> = []
  for (let r = t.row; r < t.row + t.rowSpan; r++) for (let c = t.col; c < t.col + t.colSpan; c++) out.push([r, c])
  return out
}

/**
 * What is wrong with each tile ('' when nothing): Live View drops a tile that
 * goes past its grid, and two tiles on the same cell draw one camera over
 * another, so both block saving.
 */
function tileProblems(t: Translate, tiles: Tile[], cols: number, rows: number): string[] {
  const covers = tiles.map(t => new Set(cellsOf(t).map(([r, c]) => `${r},${c}`)))
  return tiles.map((tile, i) => {
    if (tile.row + tile.rowSpan > rows || tile.col + tile.colSpan > cols) return t('windowSettings.pastEdge')
    const clash = tiles
      .map((_, j) => j)
      .filter(j => j !== i && [...covers[i]].some(k => covers[j].has(k)))
    return clash.length ? t('windowSettings.overlaps', { tiles: clash.map(n => n + 1).join(', ') }) : ''
  })
}

/** Cells of the grid no tile covers, row by row. */
function freeCells(tiles: Tile[], cols: number, rows: number): Array<[number, number]> {
  const taken = new Set(tiles.flatMap(t => cellsOf(t).map(([r, c]) => `${r},${c}`)))
  const out: Array<[number, number]> = []
  for (let r = 0; r < rows; r++) for (let c = 0; c < cols; c++) if (!taken.has(`${r},${c}`)) out.push([r, c])
  return out
}

// Custom Layout Editor Component
function CustomLayoutEditor({
  layout,
  onSave,
  onCancel,
}: {
  layout: CustomLayout
  onSave: (layout: CustomLayout) => void
  onCancel: () => void
}) {
  const { t } = useTranslation()
  const [form, setForm] = useState(layout)
  const [selectedTile, setSelectedTile] = useState<number | null>(null)

  const cols = form.grid_columns
  const rows = form.grid_rows
  const problems = tileProblems(t, form.tiles, cols, rows)
  const free = freeCells(form.tiles, cols, rows)
  const problemCount = problems.filter(Boolean).length
  const saveBlocker = form.tiles.length === 0
    ? t('windowSettings.needTile')
    : problemCount
      ? t(problemCount === 1 ? 'windowSettings.fixTiles.one' : 'windowSettings.fixTiles.other', { count: problemCount })
      : !form.name.trim()
        ? t('windowSettings.needName')
        : null

  const addTileAt = (row: number, col: number) => {
    setForm(prev => ({ ...prev, tiles: [...prev.tiles, { row, col, rowSpan: 1, colSpan: 1 }] }))
    setSelectedTile(form.tiles.length)
  }

  // A new tile goes in the first empty cell, never on top of another tile.
  const addTile = () => {
    if (free.length) addTileAt(free[0][0], free[0][1])
  }

  const fillEmpty = () => {
    setForm(prev => ({
      ...prev,
      tiles: [...prev.tiles, ...free.map(([row, col]) => ({ row, col, rowSpan: 1, colSpan: 1 }))],
    }))
  }

  const removeTile = (index: number) => {
    setForm(prev => ({
      ...prev,
      tiles: prev.tiles.filter((_, i) => i !== index),
    }))
    setSelectedTile(null)
  }

  const updateTile = (index: number, field: keyof Tile, value: number) => {
    setForm(prev => ({
      ...prev,
      tiles: prev.tiles.map((tile, i) =>
        i === index ? { ...tile, [field]: value } : tile
      ),
    }))
  }

  return (
    <Modal
      open
      title={t('windowSettings.editorTitle')}
      onClose={onCancel}
      widthClassName="w-[calc(100vw-2rem)] max-w-4xl"
      bodyClassName="p-0"
      closeOnBackdrop={false}
    >

        <div className="p-4 grid grid-cols-2 gap-6">
          {/* Left: Settings */}
          <div className="space-y-4">
            <div className="grid grid-cols-2 gap-3">
              <label className="flex flex-col gap-1">
                <span className="text-xs text-[var(--text-dim)]">{t('windowSettings.layoutName')}</span>
                <input
                  type="text"
                  className="bg-[var(--bg-2)] border border-[var(--border)] px-2 py-1 text-sm"
                  value={form.name}
                  onChange={(e) => setForm(prev => ({ ...prev, name: e.target.value }))}
                />
              </label>
              <label className="flex flex-col gap-1">
                <span className="text-xs text-[var(--text-dim)]">{t('common.description')}</span>
                <input
                  type="text"
                  className="bg-[var(--bg-2)] border border-[var(--border)] px-2 py-1 text-sm"
                  value={form.description || ''}
                  onChange={(e) => setForm(prev => ({ ...prev, description: e.target.value }))}
                />
              </label>
            </div>

            <div className="grid grid-cols-2 gap-3">
              <label className="flex flex-col gap-1">
                <span className="text-xs text-[var(--text-dim)]">{t('windowSettings.gridColumns')}</span>
                <input
                  type="number"
                  min={1}
                  max={MAX_GRID}
                  className="bg-[var(--bg-2)] border border-[var(--border)] px-2 py-1 text-sm"
                  value={cols}
                  onChange={(e) => setForm(prev => ({ ...prev, grid_columns: clampInt(e.target.value, 1, MAX_GRID, prev.grid_columns) }))}
                />
              </label>
              <label className="flex flex-col gap-1">
                <span className="text-xs text-[var(--text-dim)]">{t('windowSettings.gridRows')}</span>
                <input
                  type="number"
                  min={1}
                  max={MAX_GRID}
                  className="bg-[var(--bg-2)] border border-[var(--border)] px-2 py-1 text-sm"
                  value={rows}
                  onChange={(e) => setForm(prev => ({ ...prev, grid_rows: clampInt(e.target.value, 1, MAX_GRID, prev.grid_rows) }))}
                />
              </label>
            </div>

            <label className="flex items-center gap-2">
              <input
                type="checkbox"
                checked={form.enabled}
                onChange={(e) => setForm(prev => ({ ...prev, enabled: e.target.checked }))}
              />
              <span className="text-sm">{t('common.enabled')}</span>
            </label>

            {/* Tiles List */}
            <div className="space-y-2">
              <div className="flex items-center justify-between gap-2">
                <span className="text-sm font-medium">{t('windowSettings.tilesCount', { count: form.tiles.length })}</span>
                <div className="flex items-center gap-2">
                  <button
                    className="px-2 py-1 text-xs border border-[var(--border)] bg-[var(--panel-2)] disabled:opacity-50"
                    onClick={fillEmpty}
                    disabled={!free.length}
                    title={t('windowSettings.fillEmptyHint')}
                  >
                    {t('windowSettings.fillEmpty')}
                  </button>
                  <button
                    className="px-2 py-1 text-xs border border-[var(--accent)] bg-[var(--accent)]/10 text-[var(--accent)] inline-flex items-center gap-1 disabled:opacity-50"
                    onClick={addTile}
                    disabled={!free.length}
                    title={free.length ? t('windowSettings.addTileHint') : t('windowSettings.gridFull')}
                  >
                    <Plus size={12} /> {t('windowSettings.addTile')}
                  </button>
                </div>
              </div>

              <div className="max-h-60 overflow-auto space-y-1">
                {form.tiles.map((tile, i) => (
                  <div
                    key={i}
                    className={`p-2 border text-xs cursor-pointer ${
                      problems[i]
                        ? 'border-[var(--danger)] bg-[color-mix(in_oklab,var(--danger)_10%,transparent)]'
                        : selectedTile === i ? 'border-[var(--accent)] bg-[var(--accent)]/10' : 'border-[var(--border)] bg-[var(--bg-2)]'
                    }`}
                    onClick={() => setSelectedTile(i)}
                  >
                    <div className="flex items-center justify-between">
                      <span>
                        {t('windowSettings.tileN', { n: i + 1 })}
                        {problems[i] && <span className="ml-2 text-[var(--danger)]">{problems[i]}</span>}
                      </span>
                      <button
                        className="text-[var(--danger)] hover:text-[var(--danger)]"
                        onClick={(e) => { e.stopPropagation(); removeTile(i) }}
                        title={t('windowSettings.removeTile')}
                      >
                        <Trash2 size={12} />
                      </button>
                    </div>
                    <div className="mt-1 grid grid-cols-4 gap-2">
                      <label className="flex flex-col">
                        <span className="text-[10px] text-[var(--text-dim)]">{t('windowSettings.row')}</span>
                        <input
                          type="number"
                          min={0}
                          max={rows - 1}
                          className="bg-[var(--panel)] border border-[var(--border)] px-1 py-0.5 w-full"
                          value={tile.row}
                          onChange={(e) => updateTile(i, 'row', clampInt(e.target.value, 0, rows - 1, tile.row))}
                          onClick={(e) => e.stopPropagation()}
                        />
                      </label>
                      <label className="flex flex-col">
                        <span className="text-[10px] text-[var(--text-dim)]">{t('windowSettings.col')}</span>
                        <input
                          type="number"
                          min={0}
                          max={cols - 1}
                          className="bg-[var(--panel)] border border-[var(--border)] px-1 py-0.5 w-full"
                          value={tile.col}
                          onChange={(e) => updateTile(i, 'col', clampInt(e.target.value, 0, cols - 1, tile.col))}
                          onClick={(e) => e.stopPropagation()}
                        />
                      </label>
                      <label className="flex flex-col">
                        <span className="text-[10px] text-[var(--text-dim)]">{t('windowSettings.height')}</span>
                        <input
                          type="number"
                          min={1}
                          max={Math.max(1, rows - tile.row)}
                          className="bg-[var(--panel)] border border-[var(--border)] px-1 py-0.5 w-full"
                          value={tile.rowSpan}
                          onChange={(e) => updateTile(i, 'rowSpan', clampInt(e.target.value, 1, Math.max(1, rows - tile.row), tile.rowSpan))}
                          onClick={(e) => e.stopPropagation()}
                        />
                      </label>
                      <label className="flex flex-col">
                        <span className="text-[10px] text-[var(--text-dim)]">{t('windowSettings.width')}</span>
                        <input
                          type="number"
                          min={1}
                          max={Math.max(1, cols - tile.col)}
                          className="bg-[var(--panel)] border border-[var(--border)] px-1 py-0.5 w-full"
                          value={tile.colSpan}
                          onChange={(e) => updateTile(i, 'colSpan', clampInt(e.target.value, 1, Math.max(1, cols - tile.col), tile.colSpan))}
                          onClick={(e) => e.stopPropagation()}
                        />
                      </label>
                    </div>
                  </div>
                ))}
              </div>
            </div>
          </div>

          {/* Right: Preview */}
          <div className="space-y-2">
            <span className="text-sm font-medium">{t('windowSettings.preview')}</span>
            <div
              className="aspect-video bg-[var(--bg)] border border-[var(--border)]"
              style={{
                display: 'grid',
                gridTemplateColumns: `repeat(${cols}, 1fr)`,
                gridTemplateRows: `repeat(${rows}, 1fr)`,
                gap: '2px',
                padding: '4px',
              }}
            >
              {/* Empty cells: click one to put a tile there. */}
              {free.map(([r, c]) => (
                <button
                  key={`free-${r}-${c}`}
                  type="button"
                  className="border border-dashed border-[var(--border)] text-[var(--text-dim)] opacity-60 hover:opacity-100 hover:border-[var(--accent)] hover:text-[var(--accent)] flex items-center justify-center"
                  style={{ gridRow: `${r + 1}`, gridColumn: `${c + 1}` }}
                  onClick={() => addTileAt(r, c)}
                  title={t('windowSettings.addTileAt', { row: r, col: c })}
                >
                  <Plus size={14} />
                </button>
              ))}
              {form.tiles.map((tile, i) => {
                // A tile past the edge would make the grid grow; draw only the part inside it.
                const rowSpan = Math.max(1, Math.min(tile.rowSpan, rows - tile.row))
                const colSpan = Math.max(1, Math.min(tile.colSpan, cols - tile.col))
                return (
                  <div
                    key={i}
                    className={`flex items-center justify-center text-xs cursor-pointer ${
                      problems[i]
                        ? 'bg-[color-mix(in_oklab,var(--danger)_25%,transparent)] border-2 border-[var(--danger)] text-[var(--danger)]'
                        : selectedTile === i ? 'bg-[var(--accent)]/50 border-2 border-[var(--accent)]' : 'bg-[color-mix(in_oklab,var(--accent)_14%,transparent)] border border-[color-mix(in_oklab,var(--accent)_45%,var(--border))]'
                    }`}
                    style={{
                      gridRow: `${Math.min(tile.row, rows - 1) + 1} / span ${rowSpan}`,
                      gridColumn: `${Math.min(tile.col, cols - 1) + 1} / span ${colSpan}`,
                    }}
                    onClick={() => setSelectedTile(i)}
                  >
                    {i + 1}
                  </div>
                )
              })}
            </div>
            <div className="text-xs text-[var(--text-dim)]">
              {t('windowSettings.editorHelp')}
            </div>
          </div>
        </div>

        <div className="p-4 border-t border-[var(--border)] flex items-center justify-end gap-2">
          {saveBlocker && <span className="mr-auto text-xs text-[var(--danger)]">{saveBlocker}</span>}
          <button
            className="px-4 py-2 border border-[var(--border)] bg-[var(--panel-2)]"
            onClick={onCancel}
          >
            {t('common.cancel')}
          </button>
          <button
            className="px-4 py-2 bg-[var(--accent)] text-white disabled:opacity-50"
            onClick={() => onSave({ ...form, name: form.name.trim() })}
            disabled={!!saveBlocker}
          >
            {t('windowSettings.saveLayout')}
          </button>
        </div>
    </Modal>
  )
}
