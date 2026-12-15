import { useEffect, useRef } from 'react'
import type { StudioActionRequest } from '../../../api/studioAgentWorkspace'
import type { StudioWorkspaceAccess } from './studioWorkspaceAccess'

export function useStudioActionConfirmationReadiness({
  request,
  currentnessKey,
  access,
  canConfirm,
  canRequest,
  previewValid,
  confirming,
  contentConflict,
  isCurrent,
}: {
  request: StudioActionRequest
  currentnessKey: string
  access: StudioWorkspaceAccess
  canConfirm: boolean
  canRequest: boolean
  previewValid: boolean
  confirming: boolean
  contentConflict: boolean
  isCurrent: () => boolean
}) {
  const readiness = {
    requestId: request.id,
    currentnessKey,
    access,
    canConfirm,
    canRequest,
    confirming,
    contentConflict,
    requiresValidPreview: request.action.kind === 'run_expansion_resume',
    previewValid,
  }
  const latest = useRef(readiness)
  useEffect(() => {
    latest.current = readiness
  })

  return function canPrepare() {
    const current = latest.current
    return (
      current.requestId === request.id &&
      current.currentnessKey === currentnessKey &&
      isCurrent() &&
      current.canConfirm &&
      current.canRequest &&
      !current.confirming &&
      !current.contentConflict &&
      current.access.activeConfirmationId === null &&
      (!current.requiresValidPreview || current.previewValid)
    )
  }
}
