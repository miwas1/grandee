import type { BOQSection } from '../api/types'

/** Next unused "<section>.<n>" item number, so deleting rows never causes duplicates. */
export function nextItemCode(section: Pick<BOQSection, 'code' | 'items'>): string {
  const prefix = `${section.code || '1'}.`
  const highest = section.items.reduce((max, item) => {
    if (!item.code.startsWith(prefix)) return max
    const suffix = Number(item.code.slice(prefix.length))
    return Number.isInteger(suffix) ? Math.max(max, suffix) : max
  }, 0)
  return `${prefix}${Math.max(highest, section.items.length) + 1}`
}
