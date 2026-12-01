import { useCallback, useRef, useState } from 'react'
import {
  BracketPreview,
  BracketShortfall,
  BracketShortfallChoice,
  OwingBowler,
  fetchBracketShortfalls,
  fetchOwingBowlers,
  leaveOutBowlers,
} from '../../hooks/useBrackets'
import { Squad, Tournament } from '../../lib/types'
import { logger } from '../../lib/logger'

type AddToast = (args: { type: 'success' | 'error'; message: string; duration: number }) => void

type UseBracketGenerationFlowArgs = {
  selectedTournament: Tournament | null
  selectedSquad: Squad | null
  generateTournamentBrackets: (
    tournamentId: number,
    squadId?: number,
    bracketSize?: number,
    saveToDb?: boolean,
    forceRegenerate?: boolean,
    generationMode?: 'experimental' | 'standard' | 'auto',
    shortfallChoice?: BracketShortfallChoice,
  ) => Promise<BracketPreview>
  addToast: AddToast
  reloadAfterGeneration: () => void
  /** Programs one or two entries short of a bracket. Injectable for tests. */
  fetchShortfalls?: (tournamentId: number, squadId?: number) => Promise<BracketShortfall[]>
  /** Bowlers who still owe money. Injectable for tests. */
  fetchOwing?: (tournamentId: number, squadId?: number) => Promise<OwingBowler[]>
  /** Applies the director's "Leave out" choices. Injectable for tests. */
  leaveOut?: (tournamentId: number, playerIds: number[]) => Promise<void>
}

type UseBracketGenerationFlowResult = {
  isModalOpen: boolean
  bracketGenerationPromise: Promise<BracketPreview> | null
  /** Set while the "brackets are short" popup is waiting for the organizer. */
  pendingShortfalls: BracketShortfall[] | null
  /** Set while the "bowlers still owe" popup is waiting for the director. */
  pendingOwing: OwingBowler[] | null
  isCheckingShortfalls: boolean
  isApplyingOwingChoice: boolean
  handleGenerateBrackets: () => void
  handleOwingConfirm: (leaveOutIds: number[]) => void
  handleOwingCancel: () => void
  handleShortfallConfirm: (choice: BracketShortfallChoice) => void
  handleShortfallCancel: () => void
  handleModalClose: () => void
  handleRegenerate: () => void
  resetGenerationModalState: () => void
}

export function useBracketGenerationFlow({
  selectedTournament,
  selectedSquad,
  generateTournamentBrackets,
  addToast,
  reloadAfterGeneration,
  fetchShortfalls = fetchBracketShortfalls,
  fetchOwing = fetchOwingBowlers,
  leaveOut = leaveOutBowlers,
}: UseBracketGenerationFlowArgs): UseBracketGenerationFlowResult {
  const [isModalOpen, setIsModalOpen] = useState(false)
  const [bracketGenerationPromise, setBracketGenerationPromise] = useState<Promise<BracketPreview> | null>(null)
  const [pendingShortfalls, setPendingShortfalls] = useState<BracketShortfall[] | null>(null)
  const [isCheckingShortfalls, setIsCheckingShortfalls] = useState(false)
  const [pendingOwing, setPendingOwing] = useState<OwingBowler[] | null>(null)
  const [isApplyingOwingChoice, setIsApplyingOwingChoice] = useState(false)
  // Whether the director already decided about bowlers who owe, carried into generation.
  const includeOwingRef = useRef(false)
  // "Regenerate" from the results dialog reuses the answer the organizer just gave.
  const lastChoiceRef = useRef<BracketShortfallChoice | undefined>(undefined)

  const startBracketGeneration = useCallback((choice?: BracketShortfallChoice) => {
    if (!selectedTournament || !selectedSquad) return
    lastChoiceRef.current = choice

    const generationPromise = (choice
      ? generateTournamentBrackets(selectedTournament.id, selectedSquad.id, 8, true, true, 'experimental', choice)
      : generateTournamentBrackets(selectedTournament.id, selectedSquad.id, 8, true, true)
    )
      .then(result => {
        addToast({
          type: 'success',
          message: 'Brackets generated successfully!',
          duration: 5000,
        })
        return result
      })
      .catch(error => {
        logger.error('Bracket generation failed', { error })
        throw error
      })

    setBracketGenerationPromise(generationPromise)
    setIsModalOpen(true)
  }, [addToast, generateTournamentBrackets, selectedSquad, selectedTournament])

  const ownChoice = useCallback((): BracketShortfallChoice | undefined => (
    includeOwingRef.current ? { useByes: [], confirmShortfall: false, includeOwing: true } : undefined
  ), [])

  const checkShortfallsThenGenerate = useCallback(() => {
    if (!selectedTournament || !selectedSquad) return
    setIsCheckingShortfalls(true)
    void fetchShortfalls(selectedTournament.id, selectedSquad.id)
      .then(shortfalls => {
        if (shortfalls.length > 0) {
          setPendingShortfalls(shortfalls)
          return
        }
        startBracketGeneration(ownChoice())
      })
      .catch(error => {
        // The server still refuses a one-short program with a clear message.
        logger.warn('Bracket shortfall check failed; generating without it', { error })
        startBracketGeneration(ownChoice())
      })
      .finally(() => setIsCheckingShortfalls(false))
  }, [fetchShortfalls, ownChoice, selectedSquad, selectedTournament, startBracketGeneration])

  const handleGenerateBrackets = useCallback(() => {
    if (!selectedTournament) {
      addToast({
        type: 'error',
        message: 'Please select a tournament first',
        duration: 5000,
      })
      return
    }

    if (!selectedSquad) {
      addToast({
        type: 'error',
        message: 'Please select a squad first',
        duration: 5000,
      })
      return
    }

    // 1. Bowlers who still owe money: the director includes or leaves out each one.
    // 2. Programs one or two entries short of another bracket: byes or refunds.
    setIsCheckingShortfalls(true)
    includeOwingRef.current = false
    void fetchOwing(selectedTournament.id, selectedSquad.id)
      .then(owing => {
        if (owing.length > 0) {
          setPendingOwing(owing)
          setIsCheckingShortfalls(false)
          return
        }
        checkShortfallsThenGenerate()
      })
      .catch(error => {
        // The server still refuses to generate while bowlers owe, with a clear message.
        logger.warn('Owing bowlers check failed; continuing', { error })
        checkShortfallsThenGenerate()
      })
  }, [addToast, checkShortfallsThenGenerate, fetchOwing, selectedSquad, selectedTournament])

  const handleOwingConfirm = useCallback((leaveOutIds: number[]) => {
    if (!selectedTournament) return
    setIsApplyingOwingChoice(true)
    const applyChoice = leaveOutIds.length > 0 ? leaveOut(selectedTournament.id, leaveOutIds) : Promise.resolve()
    void applyChoice
      .then(() => {
        includeOwingRef.current = true
        setPendingOwing(null)
        checkShortfallsThenGenerate()
      })
      .catch(error => {
        logger.error('Leaving bowlers out failed', { error })
        addToast({ type: 'error', message: 'Unable to leave those bowlers out. Please try again.', duration: 5000 })
      })
      .finally(() => setIsApplyingOwingChoice(false))
  }, [addToast, checkShortfallsThenGenerate, leaveOut, selectedTournament])

  const handleOwingCancel = useCallback(() => {
    setPendingOwing(null)
  }, [])

  const handleShortfallConfirm = useCallback((choice: BracketShortfallChoice) => {
    setPendingShortfalls(null)
    startBracketGeneration({ ...choice, confirmShortfall: true, includeOwing: includeOwingRef.current })
  }, [startBracketGeneration])

  const handleShortfallCancel = useCallback(() => {
    setPendingShortfalls(null)
  }, [])

  const handleModalClose = useCallback(() => {
    setIsModalOpen(false)
    setBracketGenerationPromise(null)
    reloadAfterGeneration()
  }, [reloadAfterGeneration])

  const handleRegenerate = useCallback(() => {
    startBracketGeneration(lastChoiceRef.current)
  }, [startBracketGeneration])

  const resetGenerationModalState = useCallback(() => {
    setIsModalOpen(false)
    setBracketGenerationPromise(null)
    setPendingShortfalls(null)
    setPendingOwing(null)
  }, [])

  return {
    isModalOpen,
    bracketGenerationPromise,
    pendingShortfalls,
    pendingOwing,
    isCheckingShortfalls,
    isApplyingOwingChoice,
    handleGenerateBrackets,
    handleOwingConfirm,
    handleOwingCancel,
    handleShortfallConfirm,
    handleShortfallCancel,
    handleModalClose,
    handleRegenerate,
    resetGenerationModalState,
  }
}
