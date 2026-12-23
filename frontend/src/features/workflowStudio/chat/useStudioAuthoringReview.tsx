import { useCallback, useRef, useState } from 'react'
import type { StudioActionRequest } from '../../../api/studioAgentWorkspace'
import { StudioAgentAuthoringChangesDialog } from './StudioAgentAuthoringChangesDialog'
import { isStudioAuthoringRequest } from './studioAgentAuthoringChanges'
import { isStudioNodeCodePublishRequest } from './studioAgentNodeCodePublishChanges'
import styles from './StudioAgentActionRequest.module.css'

export function useStudioAuthoringReview({
  request,
  homeWorkspaceId,
  sessionId,
}: {
  request: StudioActionRequest
  homeWorkspaceId: string
  sessionId: string
}) {
  const authoringRequest = isStudioAuthoringRequest(request) ? request : null
  const publishRequest = isStudioNodeCodePublishRequest(request)
    ? request
    : null
  const reviewRequest = authoringRequest ?? publishRequest
  const suggestionIdentity = `${request.id}:${request.payload_hash}`
  const [openIdentity, setOpenIdentity] = useState<string | null>(null)
  const [outdatedIdentity, setOutdatedIdentity] = useState<string | null>(null)
  const [confirmationNote, setConfirmationNote] = useState<{
    identity: string
    text: string
  } | null>(null)
  const triggerRef = useRef<HTMLButtonElement>(null)
  const onCurrentnessChange = useCallback(
    (current: boolean) => {
      setOutdatedIdentity(current ? null : suggestionIdentity)
    },
    [suggestionIdentity]
  )
  const onConfirmationNoteChange = useCallback(
    (text: string | null) => {
      setConfirmationNote(
        text === null ? null : { identity: suggestionIdentity, text }
      )
    },
    [suggestionIdentity]
  )

  return {
    isAuthoring: reviewRequest !== null,
    open: reviewRequest !== null && openIdentity === suggestionIdentity,
    outdated: outdatedIdentity === suggestionIdentity,
    confirmationNote:
      confirmationNote?.identity === suggestionIdentity
        ? confirmationNote.text
        : null,
    button: ({
      busy,
      disabled,
      onOpen,
    }: {
      busy: boolean
      disabled: boolean
      onOpen: () => void
    }) =>
      reviewRequest ? (
        <button
          ref={triggerRef}
          type="button"
          className={styles.secondaryButton}
          disabled={busy || disabled}
          onClick={() => {
            onOpen()
            setOpenIdentity(suggestionIdentity)
          }}
        >
          查看变更
        </button>
      ) : null,
    dialog: reviewRequest ? (
      <StudioAgentAuthoringChangesDialog
        request={reviewRequest}
        homeWorkspaceId={homeWorkspaceId}
        sessionId={sessionId}
        open={openIdentity === suggestionIdentity}
        onClose={() => setOpenIdentity(null)}
        onRestoreFocus={() => triggerRef.current?.focus()}
        onCurrentnessChange={onCurrentnessChange}
        onConfirmationNoteChange={onConfirmationNoteChange}
      />
    ) : null,
  }
}
