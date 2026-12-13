import { useCallback, useRef, useState } from 'react'
import { api, type CsvColumns, type CsvMapping, type CsvPreview } from '../api'
import type { Label } from '../types'
import { useDialog } from '../useDialog'

const button = 'rounded-md border border-slate-700 bg-slate-800 px-3 py-1.5 text-sm text-slate-200 hover:border-slate-500 disabled:opacity-40'
const primary = 'rounded-md bg-emerald-600 px-3 py-1.5 text-sm font-medium text-white hover:bg-emerald-500 disabled:opacity-40'
const pageSize = 25
const identityFields = ['Text', 'Second text', 'Library name']

export function CsvImportDialog({ onCancel, onDone }: {
  onCancel: () => void
  onDone: (created: Label[]) => void
}) {
  const dialogRef = useRef<HTMLDivElement>(null)
  const busyRef = useRef(false)
  const [busy, setBusy] = useState(false)
  const [fileName, setFileName] = useState('')
  const [text, setText] = useState('')
  const [columns, setColumns] = useState<CsvColumns | null>(null)
  const [mapping, setMapping] = useState<CsvMapping>({})
  const [preview, setPreview] = useState<CsvPreview | null>(null)
  const [page, setPage] = useState(0)
  const [error, setError] = useState('')

  const close = useCallback(() => {
    if (!busyRef.current) onCancel()
  }, [onCancel])
  useDialog(dialogRef, close)

  const run = async (operation: () => Promise<void>) => {
    if (busyRef.current) return
    busyRef.current = true
    setBusy(true)
    setError('')
    try {
      await operation()
    } catch (e) {
      setError((e as Error).message)
    } finally {
      busyRef.current = false
      setBusy(false)
    }
  }

  const readFile = (file: File) => run(async () => {
    setFileName(file.name)
    setText('')
    setColumns(null)
    setMapping({})
    setPreview(null)
    if (file.size > 2 * 1024 * 1024) throw new Error('CSV files can be up to 2 MiB. Split this file into smaller batches.')
    const bytes = await file.arrayBuffer()
    let decoded
    try {
      decoded = new TextDecoder('utf-8', { fatal: true }).decode(bytes)
    } catch {
      throw new Error('This file is not valid UTF-8. Save it as UTF-8 CSV and try again.')
    }
    const info = await api.csvColumns(decoded)
    setText(decoded)
    setColumns(info)
    setMapping(info.mapping)
  })

  const changeMapping = (field: string, column: string) => {
    const next = { ...mapping }
    if (column === '') delete next[field]
    else next[field] = Number(column)
    setMapping(next)
    setPreview(null)
    setError('')
  }

  const checkPreview = () => run(async () => {
    setPreview(null)
    setPage(0)
    setPreview(await api.csvPreview(text, mapping))
  })

  const addLabels = () => {
    if (preview) void run(async () => onDone(await api.csvImport(text, mapping)))
  }
  const canPreview = identityFields.some((field) => field in mapping)
  const first = page * pageSize

  return (
    <div className="fixed inset-0 z-50 flex items-start justify-center overflow-y-auto bg-slate-950/80 p-4"
         role="dialog" aria-modal="true" aria-label="Import CSV spreadsheet"
         onMouseDown={(e) => { if (e.target === e.currentTarget) close() }}>
      <div ref={dialogRef} className="my-auto w-full min-w-0 max-w-4xl rounded-2xl border border-slate-700 bg-slate-900 shadow-2xl">
        <header className="flex items-center justify-between border-b border-slate-800 px-5 py-3">
          <h2 className="text-base font-semibold text-slate-100">Import CSV spreadsheet</h2>
          <button className="text-slate-400 hover:text-slate-100" disabled={busy} onClick={close} aria-label="Close">✕</button>
        </header>
        <div className="space-y-4 p-5">
          <p className="text-sm text-slate-300">
            Add labels from a UTF-8, comma-separated file with column headers, up to 1,000 rows and 64 columns.
            JSON backups preserve IDs and styling.
          </p>
          <div className="flex flex-wrap items-center gap-2">
            <input id="csv-file" type="file" accept=".csv,text/csv" disabled={busy} className="peer sr-only"
                   onChange={(e) => { const file = e.target.files?.[0]; e.target.value = ''; if (file) void readFile(file) }} />
            <label htmlFor="csv-file"
                   className={`${button} cursor-pointer peer-focus-visible:ring-2 peer-focus-visible:ring-emerald-400 peer-disabled:cursor-default peer-disabled:opacity-40`}>
              Choose CSV file
            </label>
            {fileName && <p className="break-all text-xs text-slate-400" aria-live="polite">{fileName}</p>}
          </div>
          {columns && (
            <fieldset className="min-w-0 space-y-2" disabled={busy}>
              <legend className="text-sm font-semibold text-slate-200">Map spreadsheet columns</legend>
              <p className="text-xs text-slate-400">Map at least one label text or name. Skipped fields use the label defaults.</p>
              <div className="grid grid-cols-1 gap-2 sm:grid-cols-2">
                {columns.fields.map((field, position) => (
                  <div key={field} className="min-w-0 text-xs text-slate-300">
                    <label htmlFor={`csv-field-${position}`} className="mb-1 block">{field}</label>
                    <select id={`csv-field-${position}`}
                            className="w-full rounded-md border border-slate-700 bg-slate-800 p-1.5 text-sm"
                            value={mapping[field] ?? ''} onChange={(e) => changeMapping(field, e.target.value)}>
                      <option value="">Skip</option>
                      {columns.headers.map((header, index) => index !== columns.format_column && (
                        <option key={index} value={index}>{header || 'Untitled'} (column {index + 1})</option>
                      ))}
                    </select>
                  </div>
                ))}
              </div>
            </fieldset>
          )}
          {preview && (
            <section className="space-y-2" aria-label="CSV preview">
              <h3 className="text-sm font-semibold text-slate-200" aria-live="polite">
                {preview.count} {preview.count === 1 ? 'label' : 'labels'} to add
                {' · '}{preview.labels.reduce((total, label) => total + label.qty, 0)} total copies
              </h3>
              <div className="max-h-64 overflow-auto rounded-md border border-slate-700">
                <table className="w-full text-left text-xs text-slate-200">
                  <thead className="bg-slate-800">
                    <tr>
                      {['Library name', 'Text', 'Second text', 'Qty', 'Size and colour', 'Fastener', 'Hardware', 'Tags']
                        .map((header) => <th key={header} scope="col" className="px-2 py-1.5">{header}</th>)}
                    </tr>
                  </thead>
                  <tbody>
                    {preview.labels.slice(first, first + pageSize).map((label, index) => (
                      <tr key={first + index} className="border-t border-slate-800">
                        <td className="whitespace-pre-wrap px-2 py-1.5">{label.name}</td>
                        <td className="whitespace-pre-wrap px-2 py-1.5">{label.text1.text}</td>
                        <td className="whitespace-pre-wrap px-2 py-1.5">{label.text2.text}</td>
                        <td className="px-2 py-1.5">{label.qty}</td>
                        <td className="px-2 py-1.5">{label.width_u} U · {label.surface} · {label.text_color}</td>
                        <td className="px-2 py-1.5">
                          {!label.fastener.show && 'Hidden · '}
                          {label.fastener.head} · {label.fastener.driver} · {label.fastener.shaft} · {label.fastener.threads}
                        </td>
                        <td className="px-2 py-1.5">{label.hardware}</td>
                        <td className="px-2 py-1.5">{label.tags.join(', ')}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
              {preview.count > pageSize && (
                <div className="flex items-center gap-2 text-xs text-slate-400">
                  <button className={button} disabled={busy || page === 0} onClick={() => setPage(page - 1)}>Previous</button>
                  <span>{first + 1}–{Math.min(first + pageSize, preview.count)} of {preview.count}</span>
                  <button className={button} disabled={busy || first + pageSize >= preview.count}
                          onClick={() => setPage(page + 1)}>Next</button>
                </div>
              )}
            </section>
          )}
          {error && <p className="text-sm text-red-400" role="alert">{error}</p>}
        </div>
        <footer className="flex flex-wrap justify-end gap-2 border-t border-slate-800 px-5 py-3">
          <button className={button} disabled={busy} onClick={close}>Cancel</button>
          <button className={button} disabled={busy || !columns || !canPreview} onClick={() => void checkPreview()}>Preview labels</button>
          <button className={primary} disabled={busy || !preview} onClick={addLabels}>
            {preview ? `Add ${preview.count} ${preview.count === 1 ? 'label' : 'labels'}` : 'Add labels'}
          </button>
        </footer>
      </div>
    </div>
  )
}
