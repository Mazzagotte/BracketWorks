import { useEffect, useId, useState } from 'react'
import { AlertCircle } from 'lucide-react'
import { ICON_SIZE } from '@bracketworks/ui'

import { parseScoreDraft } from '../utils/scoreUtils'
import styles from './ScoreTable.module.css'

export type ScoreField = 'game1_scratch' | 'game2_scratch' | 'game3_scratch'

export interface ScoreInputHandlers {
  onUpdateScore: (playerId: number, field: string, value: number | undefined) => void
  onCancelPendingSave: (playerId: number, field: string) => void
  onRequestZeroScore: (playerId: number, field: string) => void
}

interface ScoreInputProps extends ScoreInputHandlers {
  playerId: number
  field: ScoreField
  value: number | null | undefined
  disabled: boolean
  ariaLabel: string
  className?: string
  variant: 'table' | 'mobile'
  id?: string
  onKeyDown?: (event: React.KeyboardEvent<HTMLInputElement>) => void
}

/**
 * One game's scratch score.
 *
 * Keeps what the scorer typed as a draft so a bad value is shown and flagged instead of
 * being clipped to a valid one. Only whole numbers from 1 to 300 save as you type. A 0 is
 * held until the field is left, then the zero-score confirmation opens. A cleared field
 * saves as blank, never as 0.
 */
export function ScoreInput({
  playerId,
  field,
  value,
  disabled,
  ariaLabel,
  className,
  variant,
  id,
  onKeyDown,
  onUpdateScore,
  onCancelPendingSave,
  onRequestZeroScore,
}: ScoreInputProps) {
  const [draft, setDraft] = useState<string | null>(null)
  const errorId = useId()
  const savedValue = value ?? undefined
  const parsed = draft === null ? null : parseScoreDraft(draft)
  const error = parsed?.kind === 'invalid' ? parsed.message : null

  // Once the saved value catches up with the draft, show the saved value again.
  useEffect(() => {
    if (draft === null) return
    const current = parseScoreDraft(draft)
    if (current.kind === 'blank' && savedValue === undefined) setDraft(null)
    if (current.kind === 'score' && current.value === savedValue) setDraft(null)
  }, [draft, savedValue])

  const handleChange = (raw: string) => {
    setDraft(raw)
    const next = parseScoreDraft(raw)
    if (next.kind === 'invalid') {
      onCancelPendingSave(playerId, field)
      return
    }
    if (next.kind === 'blank') {
      if (savedValue !== undefined) onUpdateScore(playerId, field, undefined)
      else onCancelPendingSave(playerId, field)
      return
    }
    if (next.value === 0) {
      // Wait until the scorer leaves the field before asking to confirm a 0.
      if (savedValue !== 0) onCancelPendingSave(playerId, field)
      return
    }
    onUpdateScore(playerId, field, next.value)
  }

  const handleBlur = () => {
    if (draft === null) return
    const current = parseScoreDraft(draft)
    if (current.kind === 'score' && current.value === 0 && savedValue !== 0) {
      onRequestZeroScore(playerId, field)
    }
  }

  const dataAttributes = variant === 'mobile'
    ? { 'data-mobile-player': playerId, 'data-mobile-field': field }
    : { 'data-player': playerId, 'data-field': field }

  return (
    <>
      <input
        id={id}
        type="text"
        inputMode="numeric"
        autoComplete="off"
        enterKeyHint={variant === 'mobile' ? 'next' : undefined}
        {...dataAttributes}
        value={draft ?? (savedValue ?? '')}
        onChange={event => handleChange(event.target.value)}
        onBlur={handleBlur}
        onKeyDown={onKeyDown}
        onFocus={event => event.target.select()}
        disabled={disabled}
        className={className}
        aria-label={ariaLabel}
        aria-invalid={error ? true : undefined}
        aria-describedby={error ? errorId : undefined}
      />
      {error ? (
        <span id={errorId} className={styles.scoreError} role="alert">
          <AlertCircle size={ICON_SIZE.sm} aria-hidden="true" />
          {error}
        </span>
      ) : null}
    </>
  )
}
