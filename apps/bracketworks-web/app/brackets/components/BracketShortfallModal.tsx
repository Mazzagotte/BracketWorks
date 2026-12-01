import { useEffect, useState } from 'react'
import { Button, Modal, SegmentedControl } from '@bracketworks/ui'

import type { BracketShortfall, BracketShortfallChoice, BracketShortfallOutcome } from '../../hooks/useBrackets'
import styles from './BracketShortfallModal.module.css'

type Handling = 'byes' | 'refund'

interface BracketShortfallModalProps {
  shortfalls: BracketShortfall[] | null
  onCancel: () => void
  onConfirm: (choice: BracketShortfallChoice) => void
}

const plural = (count: number, one: string, many = `${one}s`) => `${count} ${count === 1 ? one : many}`
const entries = (count: number) => plural(count, 'entry', 'entries')

function describeOutcome(outcome: BracketShortfallOutcome, handling: Handling): string {
  const brackets = outcome.brackets === 0 ? 'No bracket' : plural(outcome.brackets, 'bracket')
  if (handling === 'byes') {
    return `${brackets} with ${plural(outcome.byes, 'bye')}. Nobody is refunded; the house covers the empty spots.`
  }
  return `${brackets}. ${entries(outcome.refunds)} refunded to bowlers.`
}

/**
 * Asked before generating when a bracket program (byes off) is one or two entries
 * short of another bracket. The organizer picks byes or refunds for each program
 * right here, then generates; nothing else needs to change first.
 */
export function BracketShortfallModal({ shortfalls, onCancel, onConfirm }: BracketShortfallModalProps) {
  const [handling, setHandling] = useState<Record<string, Handling>>({})

  useEffect(() => {
    if (!shortfalls) return
    setHandling(Object.fromEntries(shortfalls.map(item => [item.key, item.with_byes ? 'byes' : 'refund'])))
  }, [shortfalls])

  const confirm = () => {
    const useByes = (shortfalls ?? [])
      .filter(item => item.with_byes && handling[item.key] === 'byes')
      .map(item => item.key)
    onConfirm({ useByes })
  }

  const count = shortfalls?.length ?? 0

  return (
    <Modal
      open={shortfalls !== null}
      onClose={onCancel}
      title={count === 1 ? 'A bracket is short' : 'Some brackets are short'}
      description="Choose how to handle the extra entries, then generate."
      footer={(
        <>
          <Button variant="secondary" onClick={onCancel}>Cancel</Button>
          <Button variant="primary" onClick={confirm}>Generate brackets</Button>
        </>
      )}
    >
      <ul className={styles.programs}>
        {(shortfalls ?? []).map(item => {
          const selected = handling[item.key] ?? (item.with_byes ? 'byes' : 'refund')
          const outcome = selected === 'byes' && item.with_byes ? item.with_byes : item.without_byes
          return (
            <li key={item.key} className={styles.program}>
              <h3 className={styles.programTitle}>{item.name}</h3>
              <p className={styles.text}>
                {entries(item.entries)}, {item.short_by} short of another full bracket.
              </p>
              {item.with_byes ? (
                <SegmentedControl<Handling>
                  label={`How to handle ${item.name}`}
                  options={[
                    { value: 'byes', label: item.short_by === 1 ? 'Use a bye' : 'Use byes' },
                    { value: 'refund', label: 'Refund entries' },
                  ]}
                  value={selected}
                  onChange={value => setHandling(prev => ({ ...prev, [item.key]: value }))}
                />
              ) : (
                <p className={styles.text}>
                  Byes can&apos;t fill a bracket here, because each bracket can have only one bye.
                </p>
              )}
              <p className={styles.outcome}>{describeOutcome(outcome, selected === 'byes' && item.with_byes ? 'byes' : 'refund')}</p>
            </li>
          )
        })}
      </ul>
    </Modal>
  )
}
