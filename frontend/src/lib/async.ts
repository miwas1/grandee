/**
 * Mark a promise as handled (errors are already reported by the mutation's
 * onError toast) while still returning it, so callers such as EditableCell
 * can react to a rejection by reverting their draft.
 */
export function handled<T>(promise: Promise<T>): Promise<T> {
  promise.catch(() => undefined)
  return promise
}
