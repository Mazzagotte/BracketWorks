'use client'

import { Button, Modal } from '@bracketworks/ui'

import styles from './PublishLiveViewModal.module.css'

interface PublishLiveViewModalProps {
  open: boolean
  tournamentName: string
  busy?: boolean
  /** What happens after publishing, shown on the button ("Publish and open", "Publish and share"). */
  publishLabel?: string
  onCancel: () => void
  onPublish: () => void
}

/**
 * The warning shown every time a tournament's Live View is about to become public.
 * Live View is private until the organizer confirms here.
 */
export default function PublishLiveViewModal({
  open,
  tournamentName,
  busy = false,
  publishLabel = 'Publish live view',
  onCancel,
  onPublish,
}: PublishLiveViewModalProps) {
  return (
    <Modal
      open={open}
      onClose={onCancel}
      dismissible={!busy}
      role="alertdialog"
      size="sm"
      title="Make the live view public?"
      footer={(
        <>
          <Button variant="secondary" onClick={onCancel} disabled={busy}>Keep private</Button>
          <Button variant="primary" onClick={onPublish} disabled={busy}>
            {busy ? 'Publishing...' : publishLabel}
          </Button>
        </>
      )}
    >
      <div className={styles.body}>
        <p className={styles.text}>
          The live view for <strong>{tournamentName || 'this tournament'}</strong> is private. Once it is public,
          anyone with the link or QR code can see bowler names, scores, brackets, and side pots.
        </p>
        <p className={styles.text}>You can make it private again in Tournament settings.</p>
      </div>
    </Modal>
  )
}
