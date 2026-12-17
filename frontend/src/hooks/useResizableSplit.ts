import { useCallback, useEffect, useRef, useState } from 'react'

const STORAGE_KEY = 'grandee.billWidth'

// 680px is the default bill width: enough for the Day 3 columns (code, unit,
// money, references, grid, status) without crowding the description, while
// leaving the drawing usable beside it on a 1440px screen. The panel stays
// resizable; below 650px the bill table scrolls horizontally with its header.
export function useResizableSplit(initial = 680, min = 380, max = 900) {
  const [width, setWidth] = useState(() => {
    const stored = Number(window.localStorage.getItem(STORAGE_KEY))
    return Number.isFinite(stored) && stored >= min && stored <= max ? stored : initial
  })
  const dragging = useRef(false)

  useEffect(() => {
    window.localStorage.setItem(STORAGE_KEY, String(width))
  }, [width])

  const onPointerDown = useCallback(
    (event: React.PointerEvent<HTMLDivElement>) => {
      event.preventDefault()
      dragging.current = true
      const startX = event.clientX
      const startWidth = width
      const target = event.currentTarget
      target.setPointerCapture(event.pointerId)

      const onMove = (moveEvent: PointerEvent) => {
        if (!dragging.current) return
        const next = Math.min(max, Math.max(min, startWidth + moveEvent.clientX - startX))
        setWidth(next)
      }
      const onUp = () => {
        dragging.current = false
        target.removeEventListener('pointermove', onMove)
        target.removeEventListener('pointerup', onUp)
      }
      target.addEventListener('pointermove', onMove)
      target.addEventListener('pointerup', onUp)
    },
    [width, min, max],
  )

  return { width, onPointerDown }
}
