import { Badge, StatGroup } from '@bracketworks/ui'

import { BracketProgramDefinition } from '../../lib/types'
import { getBracketProgramLabel, summarizeEntries } from '../../lib/bracketPrograms'
import styles from './EntriesPanels.module.css'

type ProgramSummary = ReturnType<typeof summarizeEntries>['programSummaries'][number]

type SidePotSummary = {
  key: string
  name: string
  count: number
  fee: number
}

type PaymentSummary = {
  paidCount: number
  dueCount: number
  outstandingAmount: number
  creditCount: number
  creditAmount: number
}

const formatMoney = (amount: number) =>
  `$${amount.toLocaleString(undefined, { minimumFractionDigits: 0, maximumFractionDigits: 2 })}`

interface EntriesSummaryProps {
  entryTotals: {
    totalEntries: number
    totalPlayers: number
    totalRevenue: number
  }
  orderedProgramSummaries: ProgramSummary[]
  sidePotSummaries: SidePotSummary[]
  paymentSummary: PaymentSummary
  /** What the squad's bowlers owe in total: bracket entries plus side pots. */
  entryFees: { total: number; brackets: number; sidePots: number }
  entryFee: number
}

/** The entries page's key numbers: one StatGroup plus a payment status line. */
export default function EntriesSummary({
  entryTotals,
  orderedProgramSummaries,
  sidePotSummaries,
  paymentSummary,
  entryFees,
}: EntriesSummaryProps) {
  return (
    <div className={styles.summary}>
      <StatGroup
        label="Entry totals"
        items={[
          { label: 'Total entries', value: String(entryTotals.totalEntries), detail: `${entryTotals.totalPlayers} players` },
          {
            label: 'Entry fees',
            value: formatMoney(entryFees.total),
            detail: entryFees.sidePots > 0
              ? `Brackets ${formatMoney(entryFees.brackets)} · side pots ${formatMoney(entryFees.sidePots)}`
              : `${entryTotals.totalEntries} bracket ${entryTotals.totalEntries === 1 ? 'entry' : 'entries'}`,
          },
          ...orderedProgramSummaries.map(program => ({
            id: program.key,
            label: getBracketProgramLabel(program as BracketProgramDefinition),
            value: String(program.totalEntries),
            detail: program.refunds > 0
              ? `${program.expectedBrackets} ${program.expectedBrackets === 1 ? 'bracket' : 'brackets'} · ${program.refunds} overflow`
              : `${program.expectedBrackets} ${program.expectedBrackets === 1 ? 'bracket' : 'brackets'} projected`,
          })),
          ...sidePotSummaries.map(pot => ({
            id: pot.key,
            label: pot.name,
            value: String(pot.count),
            detail: pot.fee > 0 ? `$${(pot.count * pot.fee).toLocaleString()} pot` : undefined,
          })),
        ]}
      />
      <p className={styles.paymentLine} aria-label="Payment status">
        <Badge tone="success">{paymentSummary.paidCount} paid</Badge>
        <Badge tone={paymentSummary.dueCount > 0 ? 'warning' : 'neutral'}>{paymentSummary.dueCount} owe</Badge>
        <Badge tone={paymentSummary.outstandingAmount > 0 ? 'warning' : 'neutral'}>{formatMoney(paymentSummary.outstandingAmount)} outstanding</Badge>
        {paymentSummary.creditCount > 0 ? (
          <Badge tone="info">{paymentSummary.creditCount} {paymentSummary.creditCount === 1 ? 'credit' : 'credits'} · refund {formatMoney(paymentSummary.creditAmount)}</Badge>
        ) : null}
      </p>
    </div>
  )
}
