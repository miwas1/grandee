import type { BOQ, BOQSection, RateDecision } from '../api/types'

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

// ---------------------------------------------------------------------------
// Day 6: honest pricing labels, explicit rate decisions, section selector notes
// ---------------------------------------------------------------------------
const plural = (count: number, one: string, many = `${one}s`) => `${count} ${count === 1 ? one : many}`

/**
 * "Total" only when every priced row has a rate and a quantity; otherwise a
 * "Priced subtotal" with what is missing. A 0.00 rate is a price.
 */
export function pricingLabel(boq: Pick<BOQ, 'pricing'> | undefined): { label: 'Total' | 'Priced subtotal'; detail: string | null } {
  const pricing = boq?.pricing
  if (!pricing || pricing.complete) return { label: 'Total', detail: null }
  const parts: string[] = []
  if (pricing.missing_rate_count) parts.push(`${plural(pricing.missing_rate_count, 'row')} without a rate`)
  if (pricing.pending_quantity_count) parts.push(plural(pricing.pending_quantity_count, 'pending quantity', 'pending quantities'))
  return { label: 'Priced subtotal', detail: parts.join(' · ') || null }
}

export type RateChoice = '' | 'reuse' | 'replace' | 'leave_unpriced'

/** Validate the QS's rate decision for a row a moved occurrence lands on. */
export function rateDecisionFor(
  choice: RateChoice,
  rateText: string,
  oldRate: string | null,
): { decision: RateDecision } | { error: string } {
  if (!choice) return { error: 'Choose what happens to the new row’s rate.' }
  if (choice === 'reuse') {
    if (oldRate === null) return { error: 'The previous row has no rate to reuse.' }
    return { decision: { mode: 'reuse' } }
  }
  if (choice === 'leave_unpriced') return { decision: { mode: 'leave_unpriced' } }
  const cleaned = rateText.trim().replace(/,/g, '')
  if (!/^\d+(\.\d{1,2})?$/.test(cleaned)) return { error: 'Enter the replacement rate as a number (0 is allowed).' }
  return { decision: { mode: 'replace', rate: cleaned } }
}

const CATEGORY_WORDS: Record<string, [string, string]> = {
  door: ['door', 'doors'],
  window: ['window', 'windows'],
  opening: ['unclassified opening', 'unclassified openings'],
}

/** What the door/window selector deliberately left out of the bill. */
export function skippedCategoriesText(skipped: Record<string, number> | undefined | null): string {
  if (!skipped) return ''
  return Object.entries(skipped)
    .filter(([, count]) => count > 0)
    .map(([category, count]) => {
      const [one, many] = CATEGORY_WORDS[category] ?? [category, `${category}s`]
      const reason =
        category === 'door' ? 'Doors not selected' : category === 'window' ? 'Windows not selected' : 'needs both Doors and Windows'
      return `${count} ${count === 1 ? one : many} not generated (${reason}).`
    })
    .join(' ')
}
