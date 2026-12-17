import { useEffect, useRef } from 'react'

import {
  isTypingTarget,
  reviewShortcutFor,
  type ReclassifyCategory,
} from '../lib/review'

export interface ReviewShortcutHandlers {
  onNext: () => void
  onPrevious: () => void
  onConfirm: () => void
  onReject: () => void
  onRestore: () => void
  onTag: () => void
  onClassify: (category: ReclassifyCategory) => void
  onFindSimilar: () => void
  onMarkRegion: () => void
  onUndo: () => void
  onRedo: () => void
  onCancel: () => void
}

/**
 * Window-level keyboard shortcuts for the Review panel (J/K, C/Enter, X/Delete,
 * U, T, 1/2/3, F, M, Ctrl+Z / Ctrl+Shift+Z, Esc). Registered in the capture
 * phase so a handled key does not also trigger the drawing shortcuts, the
 * bill's undo stack or Delete-marker. Ignored while typing in a field, while a
 * confirm dialog is open, or while focus is on an interactive control and the
 * key is Enter (so Enter still activates focused buttons and tabs).
 */
export function useReviewShortcuts(enabled: boolean, handlers: ReviewShortcutHandlers) {
  const handlersRef = useRef(handlers)
  useEffect(() => {
    handlersRef.current = handlers
  })

  useEffect(() => {
    if (!enabled) return
    const onKeyDown = (event: KeyboardEvent) => {
      // Any open dialog (Merge confirm, Analyse Drawings, Remove marker…) owns
      // the keyboard; the Review shortcuts stay out of its way.
      if (document.querySelector('[role="dialog"]')) return
      const target = event.target as HTMLElement | null
      const shortcut = reviewShortcutFor(
        {
          key: event.key,
          ctrlKey: event.ctrlKey,
          metaKey: event.metaKey,
          shiftKey: event.shiftKey,
          altKey: event.altKey,
        },
        { typing: isTypingTarget(target) },
      )
      if (!shortcut) return
      // Let Enter activate a focused button, tab or link instead of confirming.
      if (
        shortcut === 'confirm' &&
        event.key === 'Enter' &&
        target?.closest('button, a, [role="button"], [role="tab"], summary')
      ) {
        return
      }
      event.preventDefault()
      event.stopPropagation()
      event.stopImmediatePropagation()
      const current = handlersRef.current
      switch (shortcut) {
        case 'next':
          current.onNext()
          break
        case 'previous':
          current.onPrevious()
          break
        case 'confirm':
          current.onConfirm()
          break
        case 'reject':
          current.onReject()
          break
        case 'restore':
          current.onRestore()
          break
        case 'tag':
          current.onTag()
          break
        case 'classify_door':
          current.onClassify('door')
          break
        case 'classify_window':
          current.onClassify('window')
          break
        case 'classify_opening':
          current.onClassify('opening')
          break
        case 'find_similar':
          current.onFindSimilar()
          break
        case 'mark_region':
          current.onMarkRegion()
          break
        case 'undo':
          current.onUndo()
          break
        case 'redo':
          current.onRedo()
          break
        case 'cancel':
          current.onCancel()
          break
      }
    }
    window.addEventListener('keydown', onKeyDown, true)
    return () => window.removeEventListener('keydown', onKeyDown, true)
  }, [enabled])
}
