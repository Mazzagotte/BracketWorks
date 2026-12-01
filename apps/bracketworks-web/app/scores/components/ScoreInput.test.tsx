import { cleanup, fireEvent, render, screen } from '@testing-library/react'
import { afterEach, describe, expect, it, vi } from 'vitest'

import { ScoreInput } from './ScoreInput'

function renderInput(value: number | null | undefined = undefined) {
  const handlers = {
    onUpdateScore: vi.fn(),
    onCancelPendingSave: vi.fn(),
    onRequestZeroScore: vi.fn(),
  }
  render(
    <ScoreInput
      playerId={5}
      field="game1_scratch"
      value={value}
      disabled={false}
      ariaLabel="Game 1 scratch for Pat"
      variant="table"
      {...handlers}
    />
  )
  return { input: screen.getByLabelText('Game 1 scratch for Pat') as HTMLInputElement, ...handlers }
}

describe('ScoreInput', () => {
  afterEach(cleanup)

  it('shows an error for a score over 300 instead of clipping it, and cancels the queued save', () => {
    const { input, onUpdateScore, onCancelPendingSave } = renderInput()

    fireEvent.change(input, { target: { value: '35' } })
    expect(onUpdateScore).toHaveBeenLastCalledWith(5, 'game1_scratch', 35)

    fireEvent.change(input, { target: { value: '350' } })
    expect(input.value).toBe('350')
    expect(input).toHaveAttribute('aria-invalid', 'true')
    expect(screen.getByRole('alert')).toHaveTextContent('Enter a whole number from 0 to 300. Not saved.')
    expect(onCancelPendingSave).toHaveBeenCalledWith(5, 'game1_scratch')
    expect(onUpdateScore).toHaveBeenCalledTimes(1)
  })

  it('rejects negative and decimal scores', () => {
    const { input, onUpdateScore } = renderInput()

    fireEvent.change(input, { target: { value: '-5' } })
    expect(screen.getByRole('alert')).toBeInTheDocument()
    fireEvent.change(input, { target: { value: '199.5' } })
    expect(screen.getByRole('alert')).toBeInTheDocument()
    expect(onUpdateScore).not.toHaveBeenCalled()
  })

  it('holds a 0 until the field is left, then asks for confirmation', () => {
    const { input, onUpdateScore, onRequestZeroScore } = renderInput()

    fireEvent.change(input, { target: { value: '0' } })
    expect(onUpdateScore).not.toHaveBeenCalled()
    expect(onRequestZeroScore).not.toHaveBeenCalled()

    fireEvent.blur(input)
    expect(onRequestZeroScore).toHaveBeenCalledWith(5, 'game1_scratch')
  })

  it('does not ask again when the saved score is already 0', () => {
    const { input, onRequestZeroScore } = renderInput(0)
    fireEvent.change(input, { target: { value: '0' } })
    fireEvent.blur(input)
    expect(onRequestZeroScore).not.toHaveBeenCalled()
  })

  it('clearing a saved score saves a blank, not 0', () => {
    const { input, onUpdateScore } = renderInput(180)
    fireEvent.change(input, { target: { value: '' } })
    expect(onUpdateScore).toHaveBeenCalledWith(5, 'game1_scratch', undefined)
  })
})
