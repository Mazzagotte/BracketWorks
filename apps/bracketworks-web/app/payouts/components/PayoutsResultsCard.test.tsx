import { describe, expect, it } from 'vitest'

import { netPayout } from './PayoutsResultsCard'

describe('netPayout', () => {
  it('takes what a winner still owes out of their winnings', () => {
    expect(netPayout(25, 15)).toBe(10)
  })

  it('adds a credit back to the winnings', () => {
    expect(netPayout(25, -5)).toBe(30)
  })

  it('never pays less than nothing', () => {
    expect(netPayout(10, 15)).toBe(0)
  })
})
