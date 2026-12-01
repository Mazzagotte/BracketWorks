import { cleanup, fireEvent, render, screen } from '@testing-library/react'
import { afterEach, describe, expect, it, vi } from 'vitest'

import { OwingBowlersModal } from './OwingBowlersModal'

const bowlers = [
  {
    player_id: 1, full_name: 'Jill QA-Jones', bracket_cost: 10, side_pot_cost: 5, total_due: 15,
    amount_paid: 0, balance: 15, status: 'due' as const, bracket_entries: 2, side_pots_entered: ['High Game Handicap'],
  },
  {
    player_id: 2, full_name: 'Kurt QA-King', bracket_cost: 10, side_pot_cost: 10, total_due: 20,
    amount_paid: 5, balance: 15, status: 'partial' as const, bracket_entries: 2, side_pots_entered: [],
  },
]

describe('OwingBowlersModal', () => {
  afterEach(cleanup)

  it('leaves everyone out unless the director includes them', () => {
    const onConfirm = vi.fn()
    render(<OwingBowlersModal bowlers={bowlers} busy={false} onCancel={vi.fn()} onConfirm={onConfirm} />)

    expect(screen.getByText('2 bowlers still owe money')).toBeInTheDocument()
    expect(screen.getByText('Owes $15.00 (brackets $10.00 + side pots $10.00, paid $5.00)')).toBeInTheDocument()

    const kurtGroup = screen.getByRole('group', { name: 'Brackets and side pots for Kurt QA-King' })
    fireEvent.click(kurtGroup.querySelector('button:nth-child(2)') as HTMLButtonElement)
    fireEvent.click(screen.getByRole('button', { name: 'Continue' }))

    expect(onConfirm).toHaveBeenCalledWith([1])
  })
})
