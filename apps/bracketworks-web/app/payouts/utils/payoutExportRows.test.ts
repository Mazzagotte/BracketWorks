import { describe, expect, it } from 'vitest'

import { buildPayoutExportRows, buildSidePotByPlayer, splitPotCents } from './payoutExportRows'

describe('payoutExportRows', () => {
  it('groups side-pot winnings by winner id and splits tied pots evenly', () => {
    const byPlayer = buildSidePotByPlayer([
      {
        name: 'High Game',
        pool: 120,
        status: 'complete',
        winners: [{ playerId: '11' }],
      },
      {
        name: 'High Series',
        pool: 80,
        status: 'complete',
        winners: [{ playerId: '11' }],
      },
      {
        name: 'Clean Game',
        pool: 50,
        status: 'complete',
        winners: [{ playerId: '22' }],
      },
      {
        name: 'Tied Pot',
        pool: 25,
        status: 'tied',
        winners: [{ playerId: '11' }, { playerId: '22' }],
      },
      { name: 'Pending Pot', pool: 15, status: 'pending', winners: [] },
    ])

    expect(byPlayer['11']).toEqual([
      { name: 'High Game', amount: 120, split: false, playerName: undefined },
      { name: 'High Series', amount: 80, split: false, playerName: undefined },
      { name: 'Tied Pot', amount: 12.5, split: true, playerName: undefined },
    ])
    expect(byPlayer['22']).toEqual([
      { name: 'Clean Game', amount: 50, split: false, playerName: undefined },
      { name: 'Tied Pot', amount: 12.5, split: true, playerName: undefined },
    ])
    expect(byPlayer.null).toBeUndefined()
  })

  it('builds payout rows with cent totals and program win counts', () => {
    const rows = buildPayoutExportRows(
      [
        {
          player_id: 11,
          player_name: 'Alex Lane',
          total_won: 134.7,
          winnings: [
            { bracket_name: 'Scratch A', position: '1st', payout_amount: 80, payout_percentage: 60 },
            { bracket_name: 'Handicap A', position: '2nd', payout_amount: 54.7, payout_percentage: 40 },
            { bracket_name: 'Open Bonus', position: '1st', payout_amount: 0, payout_percentage: 0 },
          ],
        },
      ],
      {
        '11': [
          { name: 'High Game', amount: 49.5, split: false },
          { name: 'High Series', amount: 50.4, split: false },
        ],
      },
      new Set(['11']),
      new Map([['11', '2026-10-09T01:05:00.000Z']]),
    )

    expect(rows).toHaveLength(1)
    expect(rows[0]).toMatchObject({
      rank: 1,
      playerName: 'Alex Lane',
      bracketTotal: 134.7,
      sidePotTotal: 99.9,
      totalWon: 234.6,
      scratchCount: 1,
      handicapCount: 1,
      otherCount: 1,
      isPaid: true,
      paidAt: '2026-10-09T01:05:00.000Z',
    })
  })

  it('uses the API share for tied pots and gives leftover cents to the first winner', () => {
    const byPlayer = buildSidePotByPlayer([
      { name: 'Odd Tie', pool: 10.01, status: 'tied', winners: [{ playerId: '1' }, { playerId: '2' }] },
      { name: 'API Shares', pool: 9, status: 'tied', winners: [{ playerId: '1', amount: 4.5 }, { playerId: '3', amount: 4.5 }] },
    ])
    expect(byPlayer['1']?.map(win => win.amount)).toEqual([5.01, 4.5])
    expect(byPlayer['2']?.map(win => win.amount)).toEqual([5])
    expect(byPlayer['3']?.map(win => win.amount)).toEqual([4.5])
  })

  it('splits pots in cents', () => {
    expect(splitPotCents(25, 2)).toEqual([12.5, 12.5])
    expect(splitPotCents(10, 3)).toEqual([3.34, 3.33, 3.33])
  })
})
