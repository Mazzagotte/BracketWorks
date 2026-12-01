import { useState, useCallback, useRef, useEffect } from 'react'
import { API, apiFetch, getMemoryAccessToken } from '../../lib/api'
import { logger } from '../../lib/logger'
import { subscribeToDataChanges } from '../../lib/api/dataChanges'

export interface Winner {
  place: number
  position: string
  player_name: string
  player_id: number
  score: number
  bracket_type: string
  bracket_name: string
  payout_percentage: number
  payout_amount: number
  prize_pool_total: number
  split_pot?: boolean
}

export interface BracketPayout {
  bracket_name: string
  bracket_type: string
  bracket_size: number
  prize_pool: number
  winners: Winner[]
  status: string
}

export interface PayoutSummary {
  calculated?: boolean
  calculated_at?: string | null
  is_finalized?: boolean
  house_take?: number
  total_prize_pool: number
  total_scratch_pool: number
  total_handicap_pool: number
  program_summaries: Array<{
    key: string
    name: string
    display_order: number
    scoring_mode: string
    total_brackets: number
    total_winners: number
    total_prize_pool: number
  }>
  scratch_brackets: BracketPayout[]
  handicap_brackets: BracketPayout[]
  winners_by_bracket: Winner[]
  /** Bowlers in the squad who owe money (positive) or have a credit (negative), by player id. */
  balances_by_player?: Record<string, number>
  side_pots?: {
    tournament_id: number
    squad_id: number | null
    entry_fee: number
    prize_amount: number
    total_pool: number
    summaries: Array<{
      key: string
      name: string
      entry_count: number
      pool: number
      status: 'empty' | 'pending' | 'complete' | 'tied'
      winning_metric: number | null
      winners: Array<{
        player_id: number
        player_name: string
        amount?: number
      }>
      winner_id: number | null
      winner_name: string | null
      winner_metric: number | null
    }>
  }
  validation: {
    is_valid: boolean
    errors: string[]
    warnings: string[]
    total_distributed: number
    total_collected: number
  }
  tournament_info: {
    id: number
    name: string
    squad_id: number | null
    entry_fees: {
      scratch: number
      handicap: number
    }
  }
}

export interface PlayerEntry {
  id: number
  name: string
  scratch_brackets_entered: number
  handicap_brackets_entered: number
  total_brackets_entered: number
  scratch_brackets_won: number
  handicap_brackets_won: number
  total_brackets_won: number
  total_amount_won: number
  scratch_amount_won: number
  handicap_amount_won: number
  placement_details: Array<{
    bracket_name: string
    bracket_type: string
    placement: number
    placement_text: string
    amount_won: number
  }>
}

export interface EntryData {
  tournament_info: {
    id: number
    name: string
    squad_id: number | null
  }
  entries: PlayerEntry[]
  summary: {
    total_players: number
    total_scratch_entries: number
    total_handicap_entries: number
    total_amount_distributed: number
    average_per_player: number
  }
}

/**
 * 'unknown' until the first load finishes; 'no' means Calculate payouts has not
 * run (or scores were unlocked since). There is no unsaved preview.
 */
export type PayoutsCalculatedState = 'unknown' | 'yes' | 'no'

export function usePayouts(tournamentId: number | null, selectedSquadId: number | null) {
  const [payoutData, setPayoutData] = useState<PayoutSummary | null>(null)
  const [calculatedState, setCalculatedState] = useState<PayoutsCalculatedState>('unknown')
  const [entryData, setEntryData] = useState<EntryData | null>(null)
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [lastRefresh, setLastRefresh] = useState<Date>(new Date())
  const payoutRequestIdRef = useRef(0)
  const entryRequestIdRef = useRef(0)

  const loadPayoutData = useCallback(async () => {
    if (!tournamentId) return

    const requestId = payoutRequestIdRef.current + 1
    payoutRequestIdRef.current = requestId
    const isActiveRequest = () => requestId === payoutRequestIdRef.current

    if (!payoutData) setLoading(true)
    setError(null)

    try {
      const token = getMemoryAccessToken()
      if (!token) {
        if (isActiveRequest()) {
          setError('Not authenticated')
          setLoading(false)
        }
        return
      }

      const squadParam = selectedSquadId ? `?squad_id=${selectedSquadId}` : ''
      const url = `/api/v1/payouts/saved/${tournamentId}${squadParam}`
      logger.debug('Loading payouts from', { url })
      
      const response = await apiFetch(API(url))

      logger.debug('Payout response status', { status: response.status })

      if (!isActiveRequest()) {
        return
      }
      
      if (response.ok) {
        const data = await response.json()
        logger.debug('Payout data loaded', { bracketCount: data ? Object.keys(data).length : 0 })
        setPayoutData(data)
        setCalculatedState('yes')
        setLastRefresh(new Date())
      } else if (response.status === 404) {
        // Payouts have not been calculated (saved) yet.
        setError(null)
        setPayoutData(null)
        setCalculatedState('no')
      } else {
        const errorData = await response.json()
        logger.error('Payout error', { errorData })
        setError(errorData.detail || 'Failed to load payout data')
      }
    } catch (error) {
      if (isActiveRequest()) {
        setError('Network error while loading payout data')
      }
      logger.error('Error loading payout data:', error)
    } finally {
      if (isActiveRequest()) {
        setLoading(false)
      }
    }
  }, [tournamentId, selectedSquadId])

  useEffect(() => {
    setCalculatedState('unknown')
    setPayoutData(null)
  }, [tournamentId, selectedSquadId])

  const loadEntryData = useCallback(async () => {
    if (!tournamentId) return

    const requestId = entryRequestIdRef.current + 1
    entryRequestIdRef.current = requestId
    const isActiveRequest = () => requestId === entryRequestIdRef.current

    try {
      const token = getMemoryAccessToken()
      if (!token) return

      const squadParam = selectedSquadId ? `?squad_id=${selectedSquadId}` : ''

      // Try the full live-entries endpoint first
      const response = await apiFetch(API(`/api/v1/payouts/live-entries/${tournamentId}${squadParam}`))

      if (!isActiveRequest()) {
        return
      }

      if (response.ok) {
        const data = await response.json()
        // If live-entries returned no players (e.g. brackets not yet generated),
        // fall through to the bowlers fallback so names are still available.
        if (data?.entries?.length > 0) {
          if (isActiveRequest()) {
            setEntryData(data)
          }
          return
        }
      }

      // Fallback: get player list so non-winners still appear in the payout list
      const bowlersParams = new URLSearchParams({ tournament_id: String(tournamentId) })
      if (selectedSquadId) {
        bowlersParams.set('squad_id', String(selectedSquadId))
      }

      const bowlerResponse = await apiFetch(API(`/api/v1/bowlers?${bowlersParams.toString()}`))

      if (!isActiveRequest()) {
        return
      }

      if (bowlerResponse.ok) {
        const bowlers = await bowlerResponse.json() as Array<{ id: number; full_name: string }>
        if (isActiveRequest()) {
          setEntryData({
            tournament_info: { id: tournamentId, name: '', squad_id: null },
            entries: bowlers.map((b): PlayerEntry => ({
              id: b.id,
              name: b.full_name,
              scratch_brackets_entered: 0,
              handicap_brackets_entered: 0,
              total_brackets_entered: 0,
              scratch_brackets_won: 0,
              handicap_brackets_won: 0,
              total_brackets_won: 0,
              total_amount_won: 0,
              scratch_amount_won: 0,
              handicap_amount_won: 0,
              placement_details: [],
            })),
            summary: {
              total_players: bowlers.length,
              total_scratch_entries: 0,
              total_handicap_entries: 0,
              total_amount_distributed: 0,
              average_per_player: 0,
            },
          })
        }
      }
    } catch (error) {
      logger.error('Error loading entry data:', error)
    }
  }, [selectedSquadId, tournamentId])

  useEffect(() => subscribeToDataChanges(['bowlers', 'scores', 'brackets', 'payouts', 'settings'], () => {
    void loadEntryData()
    void loadPayoutData()
  }), [loadEntryData, loadPayoutData])

  return {
    payoutData,
    calculatedState,
    entryData,
    loading,
    error,
    lastRefresh,
    loadPayoutData,
    loadEntryData,
    refreshPayouts: loadPayoutData
  }
}





