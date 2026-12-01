import { renderHook, act } from '@testing-library/react'
import { afterEach, describe, expect, it, vi, beforeEach } from 'vitest'
import { useScoreEditing } from './useScoreEditing'
import type { Player, Squad, Tournament } from '../../lib/types'

// Mock API and session helpers
vi.mock('../../lib/api', () => ({
  API: (path: string) => path,
  apiFetch: vi.fn(),
}))
vi.mock('../../lib/selection-session', () => ({
  getSelectedTournamentId: () => '42',
  getSelectedSquadId: () => '7',
}))

import { apiFetch } from '../../lib/api'
const mockApiFetch = apiFetch as ReturnType<typeof vi.fn>

const makePlayer = (id: number, scores?: Player['scores']): Player =>
  ({ id, firstName: 'Test', lastName: `Player${id}`, handicap: 10, average: 180, lane: id, scores } as unknown as Player)

const squad: Squad = { id: 7, name: 'A', date: '2026-01-01', time: '10:00' } as Squad
const tournament: Tournament = { id: 42, name: 'Test Tournament' } as Tournament

function buildArgs(players: Player[], overrides: Partial<Parameters<typeof useScoreEditing>[0]> = {}) {
  const setPlayers = vi.fn()
  const playersRef = { current: players }
  const selectedSquadRef = { current: squad }
  const addToast = vi.fn()
  const setPendingSaves = vi.fn()

  return {
    players,
    setPlayers,
    playersRef,
    selectedSquadRef,
    tournament,
    isScoresLocked: false,
    scoresHaveBeenUnlocked: false,
    isOnline: true,
    isMobile: false,
    sessionToken: 'test-token',
    addToast,
    pendingSaves: [],
    setPendingSaves,
    paginatedItems: players,
    ...overrides,
  }
}

describe('useScoreEditing — core behaviors', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    vi.useFakeTimers()
    vi.spyOn(window, 'confirm').mockReturnValue(true)
    vi.spyOn(window, 'prompt').mockReturnValue('Score sheet correction')
  })

  afterEach(() => {
    vi.useRealTimers()
  })

  it('rejects invalid score (> 300) and shows toast without saving', async () => {
    const player = makePlayer(1)
    const args = buildArgs([player])
    mockApiFetch.mockResolvedValue(new Response('{}', { status: 200 }))

    const { result } = renderHook(() => useScoreEditing(args))

    await act(async () => {
      await result.current.updateScore(1, 'game1_scratch', 350)
    })

    expect(args.addToast).toHaveBeenCalledWith(expect.objectContaining({ type: 'error' }))
    expect(mockApiFetch).not.toHaveBeenCalled()
  })

  it('rejects editing when scores are locked', async () => {
    const player = makePlayer(1)
    const args = buildArgs([player], { isScoresLocked: true })

    const { result } = renderHook(() => useScoreEditing(args))

    await act(async () => {
      await result.current.updateScore(1, 'game1_scratch', 200)
    })

    expect(args.addToast).toHaveBeenCalledWith(expect.objectContaining({ type: 'warning' }))
    expect(mockApiFetch).not.toHaveBeenCalled()
  })

  it('sets row state to saving then saved on successful save', async () => {
    const player = makePlayer(1, { game1_scratch: 150 } as Player['scores'])
    const args = buildArgs([player], { scoresHaveBeenUnlocked: true })
    mockApiFetch.mockResolvedValue(new Response('{}', { status: 200, headers: { 'content-type': 'application/json' } }))

    const { result } = renderHook(() => useScoreEditing(args))

    await act(async () => {
      void result.current.updateScore(1, 'game1_scratch', 200)
    })

    // Initially saving
    expect(result.current.rowSaveState[1]).toBe('saving')

    await act(async () => {
      await vi.advanceTimersByTimeAsync(600)
    })

    expect(result.current.pendingScoreCorrection).toEqual({
      playerId: 1,
      playerName: 'Test Player1',
      field: 'game1_scratch',
      previousValue: 150,
      nextValue: 200,
    })
    expect(mockApiFetch).not.toHaveBeenCalled()
    expect(window.confirm).not.toHaveBeenCalled()
    expect(window.prompt).not.toHaveBeenCalled()

    await act(async () => {
      result.current.confirmScoreCorrection('Score sheet correction')
    })

    expect(result.current.rowSaveState[1]).toBe('saved')
    expect(mockApiFetch).toHaveBeenCalledWith('/api/v1/scores/', expect.objectContaining({
      body: expect.stringContaining('"correction_reason":"Score sheet correction"'),
    }))
  })

  it('does not ask for a correction reason when filling a blank game before scores are unlocked', async () => {
    const player = makePlayer(1, { game1_scratch: null } as unknown as Player['scores'])
    const args = buildArgs([player])
    mockApiFetch.mockResolvedValue(new Response('{}', { status: 200 }))

    const { result } = renderHook(() => useScoreEditing(args))

    await act(async () => {
      void result.current.updateScore(1, 'game1_scratch', 200)
    })
    await act(async () => {
      await vi.advanceTimersByTimeAsync(600)
    })

    expect(window.confirm).not.toHaveBeenCalled()
    expect(window.prompt).not.toHaveBeenCalled()
    expect(mockApiFetch).toHaveBeenCalledWith('/api/v1/scores/', expect.objectContaining({
      body: expect.not.stringContaining('correction_reason'),
    }))
  })

  it('sets row state to failed on API error and shows toast', async () => {
    const player = makePlayer(1)
    const args = buildArgs([player])
    mockApiFetch.mockResolvedValue(new Response('error', { status: 500 }))

    const { result } = renderHook(() => useScoreEditing(args))

    await act(async () => {
      void result.current.updateScore(1, 'game1_scratch', 200)
    })

    await act(async () => {
      await vi.runAllTimersAsync()
    })

    expect(result.current.rowSaveState[1]).toBe('failed')
    expect(args.addToast).toHaveBeenCalledWith(expect.objectContaining({ type: 'error' }))
  })

  it('undo restores previous value and triggers save', async () => {
    const player = makePlayer(1, { game1_scratch: 150 } as Player['scores'])
    const args = buildArgs([player])
    mockApiFetch.mockResolvedValue(new Response('{}', { status: 200 }))

    const { result } = renderHook(() => useScoreEditing(args))

    // First edit: 150 -> 200 (with history)
    await act(async () => {
      void result.current.updateScore(1, 'game1_scratch', 200, { trackHistory: true })
    })

    expect(result.current.lastEdit).toEqual({ playerId: 1, field: 'game1_scratch', previous: 150 })

    // Undo should set the score back to 150
    await act(async () => {
      result.current.undoLastEdit()
    })

    expect(result.current.lastEdit).toBeNull()
    // setPlayers was called with an updater (optimistic update)
    expect(args.setPlayers).toHaveBeenCalled()
  })

  it('queues pending save when offline instead of calling API', async () => {
    const player = makePlayer(1)
    const args = buildArgs([player], { isOnline: false })

    const { result } = renderHook(() => useScoreEditing(args))

    await act(async () => {
      void result.current.updateScore(1, 'game1_scratch', 200)
    })

    await act(async () => {
      await vi.runAllTimersAsync()
    })

    expect(mockApiFetch).not.toHaveBeenCalled()
    expect(args.setPendingSaves).toHaveBeenCalled()
    expect(result.current.rowSaveState[1]).toBe('failed')
  })

  it('does not save when tournament context is missing', async () => {
    const player = makePlayer(1)
    const args = buildArgs([player], { sessionToken: null })

    const { result } = renderHook(() => useScoreEditing(args))

    await act(async () => {
      void result.current.updateScore(1, 'game1_scratch', 200)
    })

    await act(async () => {
      await vi.runAllTimersAsync()
    })

    expect(mockApiFetch).not.toHaveBeenCalled()
    expect(result.current.rowSaveState[1]).toBe('failed')
  })

  it('saves only the edited game and never sends blank games as 0', async () => {
    const player = makePlayer(1, { game1_scratch: 150 } as Player['scores'])
    const args = buildArgs([player])
    mockApiFetch.mockResolvedValue(new Response('{}', { status: 200 }))

    const { result } = renderHook(() => useScoreEditing(args))

    await act(async () => {
      void result.current.updateScore(1, 'game2_scratch', 180)
    })
    await act(async () => {
      await vi.advanceTimersByTimeAsync(600)
    })

    const body = JSON.parse((mockApiFetch.mock.calls[0]?.[1] as RequestInit).body as string)
    expect(body).toEqual({ player_id: 1, tournament_id: 42, squad_id: 7, game2_scratch: 180 })
  })

  it('sends a cleared game as null', async () => {
    const player = makePlayer(1, { game1_scratch: 150 } as Player['scores'])
    const args = buildArgs([player])
    mockApiFetch.mockResolvedValue(new Response('{}', { status: 200 }))

    const { result } = renderHook(() => useScoreEditing(args))

    await act(async () => {
      void result.current.updateScore(1, 'game1_scratch', undefined)
    })
    await act(async () => {
      await vi.advanceTimersByTimeAsync(600)
    })

    const body = JSON.parse((mockApiFetch.mock.calls[0]?.[1] as RequestInit).body as string)
    expect(body.game1_scratch).toBeNull()
    expect(body).not.toHaveProperty('game2_scratch')
  })

  it('does not save a 0 until it is confirmed', async () => {
    const player = makePlayer(1)
    const args = buildArgs([player])
    mockApiFetch.mockResolvedValue(new Response('{}', { status: 200 }))

    const { result } = renderHook(() => useScoreEditing(args))

    await act(async () => {
      void result.current.updateScore(1, 'game2_scratch', 0)
    })
    await act(async () => {
      await vi.advanceTimersByTimeAsync(600)
    })
    expect(mockApiFetch).not.toHaveBeenCalled()

    act(() => {
      result.current.requestZeroScore(1, 'game2_scratch')
    })
    expect(result.current.pendingZeroScore).toEqual({ playerId: 1, playerName: 'Test Player1', field: 'game2_scratch' })

    await act(async () => {
      result.current.confirmZeroScore()
    })
    await act(async () => {
      await vi.advanceTimersByTimeAsync(600)
    })

    expect(result.current.pendingZeroScore).toBeNull()
    const body = JSON.parse((mockApiFetch.mock.calls[0]?.[1] as RequestInit).body as string)
    expect(body).toMatchObject({ game2_scratch: 0, zero_confirmed: true })
  })

  it('choosing Change on the zero prompt saves nothing', async () => {
    const player = makePlayer(1)
    const args = buildArgs([player])

    const { result } = renderHook(() => useScoreEditing(args))

    act(() => {
      result.current.requestZeroScore(1, 'game3_scratch')
    })
    act(() => {
      result.current.cancelZeroScore()
    })
    await act(async () => {
      await vi.runAllTimersAsync()
    })

    expect(result.current.pendingZeroScore).toBeNull()
    expect(mockApiFetch).not.toHaveBeenCalled()
  })

  it('cancelPendingSave drops a queued save', async () => {
    const player = makePlayer(1)
    const args = buildArgs([player])

    const { result } = renderHook(() => useScoreEditing(args))

    await act(async () => {
      void result.current.updateScore(1, 'game1_scratch', 30)
    })
    act(() => {
      result.current.cancelPendingSave(1, 'game1_scratch')
    })
    await act(async () => {
      await vi.runAllTimersAsync()
    })

    expect(mockApiFetch).not.toHaveBeenCalled()
  })
})
