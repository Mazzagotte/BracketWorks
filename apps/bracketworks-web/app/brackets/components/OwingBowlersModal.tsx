import { useEffect, useState } from 'react'
import { Button, Modal, SegmentedControl } from '@bracketworks/ui'

import type { OwingBowler } from '../../hooks/useBrackets'
import styles from './BracketShortfallModal.module.css'

type Choice = 'include' | 'leave-out'

interface OwingBowlersModalProps {
  bowlers: OwingBowler[] | null
  busy: boolean
  onCancel: () => void
  onConfirm: (leaveOutIds: number[]) => void
}

const money = (amount: number) =>
  `$${amount.toLocaleString(undefined, { minimumFractionDigits: 2, maximumFractionDigits: 2 })}`

function describeOwed(bowler: OwingBowler): string {
  const parts = [
    bowler.bracket_cost > 0 ? `brackets ${money(bowler.bracket_cost)}` : null,
    bowler.side_pot_cost > 0 ? `side pots ${money(bowler.side_pot_cost)}` : null,
  ].filter(Boolean)
  const paid = bowler.amount_paid > 0 ? `, paid ${money(bowler.amount_paid)}` : ''
  return `Owes ${money(bowler.balance)} (${parts.join(' + ')}${paid})`
}

/**
 * Asked before generating brackets when bowlers in the squad still owe money.
 * For each one the director chooses Include (stays in; any winnings are paid net of what
 * they owe) or Leave out (their bracket and side pot entries are removed; anything they
 * already paid becomes a credit to refund). Leave out is preselected.
 */
export function OwingBowlersModal({ bowlers, busy, onCancel, onConfirm }: OwingBowlersModalProps) {
  const [choices, setChoices] = useState<Record<number, Choice>>({})

  useEffect(() => {
    if (!bowlers) return
    setChoices(Object.fromEntries(bowlers.map(bowler => [bowler.player_id, 'leave-out' as Choice])))
  }, [bowlers])

  const count = bowlers?.length ?? 0
  const leaveOutIds = (bowlers ?? [])
    .filter(bowler => (choices[bowler.player_id] ?? 'leave-out') === 'leave-out')
    .map(bowler => bowler.player_id)

  return (
    <Modal
      open={bowlers !== null}
      onClose={onCancel}
      dismissible={!busy}
      title={count === 1 ? '1 bowler still owes money' : `${count} bowlers still owe money`}
      description="Choose who goes into brackets and side pots. Included bowlers who win are paid their winnings minus what they owe."
      footer={(
        <>
          <Button variant="secondary" onClick={onCancel} disabled={busy}>Cancel</Button>
          <Button variant="primary" onClick={() => onConfirm(leaveOutIds)} disabled={busy}>
            {busy ? 'Saving...' : 'Continue'}
          </Button>
        </>
      )}
    >
      <ul className={styles.programs}>
        {(bowlers ?? []).map(bowler => {
          const choice = choices[bowler.player_id] ?? 'leave-out'
          return (
            <li key={bowler.player_id} className={styles.program}>
              <h3 className={styles.programTitle}>{bowler.full_name}</h3>
              <p className={styles.text}>{describeOwed(bowler)}</p>
              <SegmentedControl<Choice>
                label={`Brackets and side pots for ${bowler.full_name}`}
                options={[
                  { value: 'leave-out', label: 'Leave out' },
                  { value: 'include', label: 'Include' },
                ]}
                value={choice}
                onChange={value => setChoices(prev => ({ ...prev, [bowler.player_id]: value }))}
              />
              <p className={styles.outcome}>
                {choice === 'leave-out'
                  ? bowler.amount_paid > 0
                    ? `Removed from brackets and side pots. ${money(bowler.amount_paid)} already paid becomes a credit to refund.`
                    : 'Removed from brackets and side pots. Nothing is owed after that.'
                  : 'Stays in brackets and side pots. Any winnings are paid minus what they owe.'}
              </p>
            </li>
          )
        })}
      </ul>
    </Modal>
  )
}
