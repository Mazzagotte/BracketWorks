import { useEffect, useState } from 'react'

import { apiClient } from '../../lib/api'
import { logger } from '../../lib/logger'

/** Money from the saved payouts for one squad (what the Payouts page shows). */
export interface SquadPayoutTotals {
  /** Bracket and side pot payouts together. */
  prizeFund: number
  /** House share of brackets and side pots. */
  house: number
}

type SavedPayoutResponse = {
  total_prize_pool?: number | null
  house_take?: number | null
  side_pots?: { total_pool?: number | null; house_take?: number | null } | null
}

/**
 * Loads saved payout totals for the squad the dashboard is showing, so its numbers
 * match the Payouts page. Null until payouts are calculated for that squad.
 */
export function useSquadPayoutTotals({
  tournamentId,
  squadId,
  hasPayoutSummary,
  refreshKey = 0,
}: {
  tournamentId: number | null
  squadId: number | null
  hasPayoutSummary: boolean
  refreshKey?: number
}): SquadPayoutTotals | null {
  const [totals, setTotals] = useState<SquadPayoutTotals | null>(null)

  useEffect(() => {
    if (!tournamentId || squadId == null || !hasPayoutSummary) {
      setTotals(null)
      return
    }
    let cancelled = false
    apiClient.get<SavedPayoutResponse>(`/api/v1/payouts/saved/${tournamentId}?squad_id=${squadId}`, false)
      .then(data => {
        if (cancelled) return
        setTotals({
          prizeFund: Number(data.total_prize_pool ?? 0) + Number(data.side_pots?.total_pool ?? 0),
          house: Number(data.house_take ?? 0) + Number(data.side_pots?.house_take ?? 0),
        })
      })
      .catch(error => {
        // 404 means payouts were cleared (for example scores were unlocked).
        if (!cancelled) setTotals(null)
        logger.info('Saved payouts not available for dashboard', { tournamentId, squadId, error })
      })
    return () => { cancelled = true }
  }, [hasPayoutSummary, refreshKey, squadId, tournamentId])

  return totals
}
