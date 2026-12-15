import { Fragment, useEffect, useRef } from 'react'
import type { Drawing, Sheet } from '../api/types'
import { usePdfDocument } from '../lib/pdf'

export function SheetRail({
  drawings,
  activeSheetId,
  onSelect,
}: {
  drawings: Drawing[]
  activeSheetId: string | null
  onSelect: (sheetId: string) => void
}) {
  return (
    <aside className="sheet-rail" aria-label="Drawing sheets">
      {drawings.length === 0 ? <div className="rail-label">No sheets</div> : null}
      {drawings.map((drawing) => (
        <Fragment key={drawing.id}>
          <div className="rail-label" title={drawing.title || drawing.original_filename}>
            {drawing.title || drawing.original_filename}
          </div>
          {drawing.sheets.map((sheet) => (
            <SheetThumbnail
              key={sheet.id}
              sheet={sheet}
              active={sheet.id === activeSheetId}
              onSelect={() => onSelect(sheet.id)}
            />
          ))}
        </Fragment>
      ))}
    </aside>
  )
}

function SheetThumbnail({
  sheet,
  active,
  onSelect,
}: {
  sheet: Sheet
  active: boolean
  onSelect: () => void
}) {
  const canvasRef = useRef<HTMLCanvasElement>(null)
  const { document } = usePdfDocument(sheet.drawing_id)

  useEffect(() => {
    if (!document || !canvasRef.current) return
    let cancelled = false
    ;(async () => {
      try {
        const page = await document.getPage(sheet.page_number)
        if (cancelled || !canvasRef.current) return
        const base = page.getViewport({ scale: 1, rotation: 0 })
        const scale = 68 / base.width
        const viewport = page.getViewport({ scale, rotation: sheet.rotation })
        const dpr = Math.min(window.devicePixelRatio || 1, 2)
        const canvas = canvasRef.current
        canvas.width = Math.max(1, Math.round(viewport.width * dpr))
        canvas.height = Math.max(1, Math.round(viewport.height * dpr))
        canvas.style.width = '100%'
        canvas.style.height = 'auto'
        const context = canvas.getContext('2d')
        if (!context) return
        context.save()
        context.fillStyle = '#ffffff'
        context.fillRect(0, 0, canvas.width, canvas.height)
        context.restore()
        await page.render({ canvas, canvasContext: context, viewport, transform: dpr !== 1 ? [dpr, 0, 0, dpr, 0, 0] : undefined })
          .promise
      } catch {
        /* the main stage reports rendering failures */
      }
    })()
    return () => {
      cancelled = true
    }
  }, [document, sheet.page_number, sheet.rotation])

  return (
    <button
      type="button"
      className={`sheet-thumb${active ? ' active' : ''}`}
      onClick={onSelect}
      aria-pressed={active}
      aria-label={`Open ${sheet.full_label}, ${sheet.entity_count} marker${sheet.entity_count === 1 ? '' : 's'}`}
      title={sheet.full_label}
    >
      <canvas ref={canvasRef} aria-hidden="true" />
      <span className="thumb-caption">
        <span className="thumb-number">{sheet.sheet_number || `p${sheet.page_number}`}</span>
        <span className="thumb-count">
          {sheet.entity_count > 0 ? `${sheet.entity_count} mk` : '—'}
        </span>
      </span>
    </button>
  )
}
