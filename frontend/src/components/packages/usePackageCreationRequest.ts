import { useRef } from 'react'
import {
  createReleasePackage,
  type PackageAttempt,
} from '../../hooks/packageCreation'
import { useUiStore } from '../../stores/uiStore'
import type { JobState } from '../../stores/job/state'
import { recordPackageCreation } from './packageCreationReceipt'

export function usePackageCreationRequest(
  workspaceId: string | undefined,
  batchPackage: JobState['batchPackage']
) {
  const setPackageDialogOpen = useUiStore(
    (state) => state.setWorkspacePackageDialogOpen
  )
  const attempt = useRef<PackageAttempt | null>(null)
  const inFlight = useRef<ReturnType<typeof createReleasePackage> | null>(null)

  return (name?: string) => {
    if (inFlight.current) return inFlight.current
    const request = createReleasePackage(
      workspaceId,
      attempt,
      batchPackage,
      (result) => {
        if (workspaceId) recordPackageCreation(workspaceId, result, name)
        setPackageDialogOpen(true)
      },
      name
    )
    const tracked = request.finally(() => {
      if (inFlight.current === tracked) inFlight.current = null
    })
    inFlight.current = tracked
    return tracked
  }
}
