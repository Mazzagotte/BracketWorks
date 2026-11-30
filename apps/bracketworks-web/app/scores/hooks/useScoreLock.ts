'use client'

import { useState, useEffect, useCallback } from 'react'
import { useRouter } from 'next/navigation'
import { Tournament, Squad } from '../../lib/types'
import { storage } from '../../lib/storage'
import { getScoresLockKey } from '../../lib/storageKeys'
import { apiClient } from '../../lib/api'
import { handleApiError } from '../../lib/errors'

type AddToast = (args: { message: string; type: 'success' | 'warning' | 'error'; duration?: number }) => void

export interface UseScoreLockResult {
  isScoresLocked: boolean
  scoresHaveBeenUnlocked: boolean
  unlockScoresTable: (reason: string) => Promise<boolean>
  unlockPayoutsAndGo: () => Promise<void>
}

/**
 * Owns scores-lock state and payout navigation.
 * Lock is stored in localStorage so it survives navigation between
 * the scores and payouts pages within the same session.
 */
export function useScoreLock(
  tournament: Tournament | null,
  selectedSquad: Squad | null,
  addToast: AddToast,
): UseScoreLockResult {
  const router = useRouter()
  const [isScoresLocked, setIsScoresLocked] = useState(false)
  const [scoresHaveBeenUnlocked, setScoresHaveBeenUnlocked] = useState(false)

  // Re-evaluate lock on tournament/squad change
  useEffect(() => {
    const tournamentId = tournament?.id ?? null
    const squadId = selectedSquad?.id ?? null
    const lockKey = getScoresLockKey(tournamentId, squadId)
    if (!lockKey || !tournamentId) { setIsScoresLocked(false); return }
    let active = true
    apiClient.get<{ scores_locked: boolean; scores_have_been_unlocked: boolean }>(`/api/v1/tournament-lifecycle/${tournamentId}`, false)
      .then(result => {
        if (!active) return
        setIsScoresLocked(result.scores_locked)
        setScoresHaveBeenUnlocked(result.scores_have_been_unlocked)
        if (result.scores_locked) storage.setItem(lockKey, '1'); else storage.removeItem(lockKey)
      })
      .catch(() => { if (active) setIsScoresLocked(storage.getItem(lockKey) === '1') })
    return () => { active = false }
  }, [tournament, selectedSquad])

  const unlockPayoutsAndGo = useCallback(async () => {
    const tournamentId = tournament?.id ?? null
    const squadId = selectedSquad?.id ?? null

    if (tournamentId) {
      // Locking scores calculates and saves payouts on the server in the same step.
      try {
        const result = await apiClient.post<{ payouts_saved?: number }>(
          `/api/v1/scores/${tournamentId}/lock`,
          { reason: 'Scores confirmed for payout calculation' },
        )
        if (result?.payouts_saved === 0) {
          addToast({ message: 'Scores locked, but no brackets were found, so no payouts were calculated.', type: 'warning', duration: 5000 })
        }
      } catch (error) {
        addToast({ message: handleApiError(error).message, type: 'error', duration: 5000 })
        return
      }
      const lockKey = getScoresLockKey(tournamentId, squadId)
      if (lockKey) storage.setItem(lockKey, '1')
      setIsScoresLocked(true)
    }

    router.push('/payouts')
  }, [addToast, router, selectedSquad, tournament])

  const unlockScoresTable = useCallback(async (reason: string) => {
    const tournamentId = tournament?.id ?? null
    const squadId = selectedSquad?.id ?? null
    if (!tournamentId) return false

    const trimmedReason = reason.trim()
    if (!trimmedReason) {
      addToast({ message: 'A reason is required to unlock scores.', type: 'warning', duration: 3500 })
      return false
    }
    try {
      await apiClient.post(`/api/v1/scores/${tournamentId}/unlock`, { reason: trimmedReason })
    } catch (error) {
      addToast({ message: handleApiError(error).message, type: 'error', duration: 5000 })
      return false
    }

    const lockKey = getScoresLockKey(tournamentId, squadId)
    if (lockKey) storage.removeItem(lockKey)
    setIsScoresLocked(false)
    setScoresHaveBeenUnlocked(true)

    addToast({
      message: 'Scores unlocked. Saved payouts were cleared until Calculate payouts is run again.',
      type: 'success',
      duration: 4000,
    })
    return true
  }, [addToast, selectedSquad, tournament])

  return { isScoresLocked, scoresHaveBeenUnlocked, unlockScoresTable, unlockPayoutsAndGo }
}
