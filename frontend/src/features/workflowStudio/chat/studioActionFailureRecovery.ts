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
  const assessment = await recoverStudioActionConfirmation(props)
  if (conflict && assessment.outcome === 'rejected') {
    setConflictIdentity(conflict)
  }
  return assessment
}
