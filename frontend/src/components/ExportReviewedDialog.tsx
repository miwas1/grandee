import { useRef, useState } from 'react'
import { Download } from 'lucide-react'

import type { PricingMode } from '../api/types'
import { Modal } from './ui'

/**
 * Day 6: the reviewed workbook is either a priced bill (every priced row has
 * a rate; 0.00 counts) or an explicitly marked quantity-only bill. A partial
 * sum is never issued as a completed priced bill. One export runs at a time.
 */
export function ExportReviewedDialog({
  missingRateCount,
  currency,
  onClose,
  onExport,
}: {
  missingRateCount: number
  currency: string
  onClose: () => void
  onExport: (pricing: PricingMode) => Promise<void>
}) {
  const [pricing, setPricing] = useState<PricingMode>(missingRateCount ? 'quantity_only' : 'priced')
  const [chosen, setChosen] = useState(missingRateCount === 0)
  const [busy, setBusy] = useState(false)
  const inFlight = useRef(false)

  const run = async () => {
    if (inFlight.current) return
    inFlight.current = true
    setBusy(true)
    try {
      await onExport(pricing)
    } finally {
      inFlight.current = false
      setBusy(false)
    }
  }

  return (
    <Modal
      title="Export reviewed workbook"
      description="The reviewed workbook contains verified quantities only. Choose how it is priced."
      onClose={busy ? () => undefined : onClose}
      labelledBy="export-reviewed-title"
    >
      <fieldset className="rate-decision">
        <legend>Pricing</legend>
        <label className="check-row">
          <input
            type="radio"
            name="export-pricing"
            value="priced"
            checked={pricing === 'priced'}
            disabled={missingRateCount > 0}
            onChange={() => {
              setPricing('priced')
              setChosen(true)
            }}
          />
          Priced bill ({currency}) — every priced row has a rate
        </label>
        {missingRateCount > 0 ? (
          <div className="entity-sub" role="note">
            {missingRateCount} {missingRateCount === 1 ? 'row' : 'rows'} without a rate. Enter the rates (0.00 is a valid
            rate) to issue a priced bill.
          </div>
        ) : null}
        <label className="check-row">
          <input
            type="radio"
            name="export-pricing"
            value="quantity_only"
            checked={pricing === 'quantity_only' && chosen}
            onChange={() => {
              setPricing('quantity_only')
              setChosen(true)
            }}
          />
          Quantity-only bill — rates left blank and the workbook marked “QUANTITY-ONLY (rates not issued)”
        </label>
      </fieldset>
      <div className="modal-actions">
        <button type="button" className="btn" onClick={onClose} disabled={busy}>
          Cancel
        </button>
        <button type="button" className="btn btn-primary" onClick={() => void run()} disabled={busy || !chosen} aria-busy={busy}>
          <Download size={12} /> {busy ? 'Exporting…' : 'Export reviewed'}
        </button>
      </div>
    </Modal>
  )
}
