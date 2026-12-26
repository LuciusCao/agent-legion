import { useJobStore } from '../stores/jobStore'
import { usePackageCreationRequest } from '../components/packages/usePackageCreationRequest'
import type { UpgradeMode } from '../types/jobTypes'

export function useWorkspacePackageActions(workspaceId: string | undefined) {
  const batchPackage = useJobStore((state) => state.batchPackage)
  const batchClearPacked = useJobStore((state) => state.batchClearPacked)
  const batchUpgradeWorkflow = useJobStore(
    (state) => state.batchUpgradeWorkflow
  )
  const handlePackage = usePackageCreationRequest(workspaceId, batchPackage)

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
