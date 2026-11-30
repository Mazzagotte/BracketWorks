export type AggregatedWinner = {
  player_id: number
  player_name: string
  /** Brackets plus side pots: what the desk hands this bowler. */
  total_won: number
  /** Bracket winnings only. Missing on older callers, where total_won is brackets only. */
  bracket_won?: number
  side_pot_won?: number
  winnings: Array<{
    bracket_name: string
    position: string
    payout_amount: number
    payout_percentage: number
    split_pot?: boolean
  }>
}

export type SidePotWin = { name: string; amount: number; split: boolean; playerName?: string }
export type SidePotByPlayer = Record<string, SidePotWin[]>

type SidePotSummaryForExport = {
  name: string
  pool: number
  status?: 'empty' | 'pending' | 'complete' | 'tied'
  winners?: Array<{
    playerId?: string
    player_id?: number
    playerName?: string
    player_name?: string
    amount?: number
  }>
  winnerId?: string | number | null
}

export type PayoutExportRow = {
  rank: number
  playerName: string
  bracketTotal: number
  sidePotTotal: number
  totalWon: number
  scratchCount: number
  handicapCount: number
  otherCount: number
  isPaid: boolean
  paidAt?: string | null
}

export const roundCents = (value: number): number => Math.round(value * 100) / 100

/** Even split of a pot in cents; leftover cents go to the first winners listed (matches the API). */
export function splitPotCents(pool: number, winnerCount: number): number[] {
  if (winnerCount <= 0) return []
  const totalCents = Math.round(pool * 100)
  const base = Math.floor(totalCents / winnerCount)
  const leftover = totalCents - base * winnerCount
  return Array.from({ length: winnerCount }, (_, index) => (base + (index < leftover ? 1 : 0)) / 100)
}

/** Side-pot winnings per bowler. A tied pot is split evenly between the tied bowlers. */
export function buildSidePotByPlayer(
  summaries: SidePotSummaryForExport[],
): SidePotByPlayer {
  const map: SidePotByPlayer = {}
  const add = (id: string, win: SidePotWin) => {
    if (!map[id]) map[id] = []
    map[id].push(win)
  }
  for (const pot of summaries) {
    const winners = Array.isArray(pot.winners) ? pot.winners : []
    if ((pot.status === 'complete' || pot.status === 'tied') && winners.length > 0) {
      const shares = splitPotCents(pot.pool, winners.length)
      winners.forEach((winner, index) => {
        const resolvedId = winner?.playerId ?? winner?.player_id
        if (resolvedId == null) return
        add(String(resolvedId), {
          name: pot.name,
          amount: typeof winner.amount === 'number' ? winner.amount : shares[index] ?? 0,
          split: winners.length > 1,
          playerName: winner.playerName ?? winner.player_name,
        })
      })
    } else if (!pot.status && pot.winnerId != null) {
      // Backward compatibility with legacy payloads.
      add(String(pot.winnerId), { name: pot.name, amount: pot.pool, split: false })
    }
  }
  return map
}

export function buildPayoutExportRows(
  winners: AggregatedWinner[],
  sidePotByPlayer: SidePotByPlayer,
  paidKeys: Set<string>,
  paidRecords?: ReadonlyMap<string, string | null>,
): PayoutExportRow[] {
  return winners.map((winner, index) => {
    const key = String(winner.player_id ?? winner.player_name)
    const sidePotWins = sidePotByPlayer[String(winner.player_id)] ?? []
    const sidePotTotal = sidePotWins.reduce((sum, pot) => sum + pot.amount, 0)
    const scratchWins = winner.winnings.filter(w => w.bracket_name?.toLowerCase().includes('scratch'))
    const handicapWins = winner.winnings.filter(w => w.bracket_name?.toLowerCase().includes('handicap'))
    const otherWins = winner.winnings.filter(w =>
      !w.bracket_name?.toLowerCase().includes('scratch') &&
      !w.bracket_name?.toLowerCase().includes('handicap'),
    )

    // Cents, not whole dollars: a split pot can pay $12.50 each.
    const bracketTotal = roundCents(winner.bracket_won ?? winner.total_won)
    const roundedSidePotTotal = roundCents(sidePotTotal)

    return {
      rank: index + 1,
      playerName: winner.player_name,
      bracketTotal,
      sidePotTotal: roundedSidePotTotal,
      totalWon: roundCents(bracketTotal + roundedSidePotTotal),
      scratchCount: scratchWins.length,
      handicapCount: handicapWins.length,
      otherCount: otherWins.length,
      isPaid: paidKeys.has(key),
      paidAt: paidKeys.has(key) ? paidRecords?.get(key) ?? null : null,
    }
  })
}
