import { useCallback, useRef, useState } from 'react'
import { BracketPreview, BracketShortfall, BracketShortfallChoice, fetchBracketShortfalls } from '../../hooks/useBrackets'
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
}

type UseBracketGenerationFlowResult = {
  isModalOpen: boolean
  bracketGenerationPromise: Promise<BracketPreview> | null
  /** Set while the "brackets are short" popup is waiting for the organizer. */
  pendingShortfalls: BracketShortfall[] | null
  isCheckingShortfalls: boolean
  handleGenerateBrackets: () => void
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
}: UseBracketGenerationFlowArgs): UseBracketGenerationFlowResult {
  const [isModalOpen, setIsModalOpen] = useState(false)
  const [bracketGenerationPromise, setBracketGenerationPromise] = useState<Promise<BracketPreview> | null>(null)
  const [pendingShortfalls, setPendingShortfalls] = useState<BracketShortfall[] | null>(null)
  const [isCheckingShortfalls, setIsCheckingShortfalls] = useState(false)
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

    // Ask first when a program is one or two entries short of another bracket.
    setIsCheckingShortfalls(true)
    void fetchShortfalls(selectedTournament.id, selectedSquad.id)
      .then(shortfalls => {
        if (shortfalls.length > 0) {
          setPendingShortfalls(shortfalls)
          return
        }
        startBracketGeneration()
      })
      .catch(error => {
        // The server still refuses a one-short program with a clear message.
        logger.warn('Bracket shortfall check failed; generating without it', { error })
        startBracketGeneration()
      })
      .finally(() => setIsCheckingShortfalls(false))
  }, [addToast, fetchShortfalls, selectedSquad, selectedTournament, startBracketGeneration])

  const handleShortfallConfirm = useCallback((choice: BracketShortfallChoice) => {
    setPendingShortfalls(null)
    startBracketGeneration(choice)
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
  }, [])

  return {
    isModalOpen,
    bracketGenerationPromise,
    pendingShortfalls,
    isCheckingShortfalls,
    handleGenerateBrackets,
    handleShortfallConfirm,
    handleShortfallCancel,
    handleModalClose,
    handleRegenerate,
    resetGenerationModalState,
  }
}
