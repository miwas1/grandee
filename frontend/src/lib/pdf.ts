import { useEffect, useRef, useState } from 'react'
import * as pdfjsLib from 'pdfjs-dist'
import type { PDFDocumentProxy } from 'pdfjs-dist'
import workerUrl from 'pdfjs-dist/build/pdf.worker.min.mjs?url'

pdfjsLib.GlobalWorkerOptions.workerSrc = workerUrl

const documentCache = new Map<string, Promise<PDFDocumentProxy>>()

export function loadPdf(drawingId: string): Promise<PDFDocumentProxy> {
  const cached = documentCache.get(drawingId)
  if (cached) return cached
  const promise = pdfjsLib
    .getDocument({ url: `/api/drawings/${drawingId}/file`, isEvalSupported: false })
    .promise
  documentCache.set(drawingId, promise)
  return promise
}

export function clearPdfCache(drawingId?: string) {
  if (drawingId) documentCache.delete(drawingId)
  else documentCache.clear()
}

export function usePdfDocument(drawingId: string | null) {
  const [document, setDocument] = useState<PDFDocumentProxy | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [loading, setLoading] = useState(false)
  const [attempt, setAttempt] = useState(0)
  const mounted = useRef(true)

  useEffect(() => {
    mounted.current = true
    return () => {
      mounted.current = false
    }
  }, [])

  useEffect(() => {
    if (!drawingId) {
      setDocument(null)
      setError(null)
      setLoading(false)
      return
    }
    let active = true
    setLoading(true)
    setError(null)
    loadPdf(drawingId)
      .then((doc) => {
        if (!active || !mounted.current) return
        setDocument(doc)
        setLoading(false)
      })
      .catch((cause: unknown) => {
        if (!active || !mounted.current) return
        documentCache.delete(drawingId)
        setDocument(null)
        setError(cause instanceof Error ? cause.message : 'The drawing could not be rendered.')
        setLoading(false)
      })
    return () => {
      active = false
    }
  }, [drawingId, attempt])

  return {
    document,
    loading,
    error,
    retry: () => setAttempt((value) => value + 1),
  }
}
