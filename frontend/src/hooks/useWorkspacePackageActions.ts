import { useRef } from 'react'
import { useJobStore } from '../stores/jobStore'
import { useUiStore } from '../stores/uiStore'
import { createReleasePackage, type PackageAttempt } from './packageCreation'
import type { UpgradeMode } from '../types/jobTypes'

export function useWorkspacePackageActions(workspaceId: string | undefined) {
  const batchPackage = useJobStore((state) => state.batchPackage)
  const batchClearPacked = useJobStore((state) => state.batchClearPacked)
  const batchUpgradeWorkflow = useJobStore(
    (state) => state.batchUpgradeWorkflow
  )
  const setPackageDialogOpen = useUiStore(
    (state) => state.setWorkspacePackageDialogOpen
  )
  const packageAttempt = useRef<PackageAttempt | null>(null)
  const handlePackage = () =>
    createReleasePackage(workspaceId, packageAttempt, batchPackage, () =>
      setPackageDialogOpen(true)
    )

  const handleClearPacked = async () => {
    if (!workspaceId) return
    await batchClearPacked(workspaceId)
  }

  const handleUpgradeWorkflow = async (
    jobIds?: string[],
    mode: UpgradeMode = 'clean'
  ) => {
    if (!workspaceId) return
    await batchUpgradeWorkflow(workspaceId, jobIds, mode)
  }

  return { handlePackage, handleClearPacked, handleUpgradeWorkflow }
}
