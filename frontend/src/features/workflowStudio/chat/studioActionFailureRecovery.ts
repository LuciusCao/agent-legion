import type { Dispatch, SetStateAction } from 'react'
import {
  recoverStudioActionConfirmation,
  studioActionConflictIdentity,
} from './studioActionConfirmationRecovery'

type Recovery = Parameters<typeof recoverStudioActionConfirmation>[0]

export async function settleStudioActionConfirmationFailure({
  setConflictIdentity,
  ...props
}: Recovery & {
  setConflictIdentity: Dispatch<SetStateAction<string | null>>
}) {
  const conflict = studioActionConflictIdentity(
    props.cause,
    props.sessionId,
    props.request
  )
  if (conflict) setConflictIdentity(conflict)
  const retryable = await recoverStudioActionConfirmation(props)
  if (conflict) {
    setConflictIdentity((current) =>
      current === conflict && retryable ? null : current
    )
  }
}
