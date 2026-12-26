import { fetchWorkspaceReleaseManifest } from '../api/workspaceReleaseManifest'
import { newSubmissionKey } from '../features/sharedResources/sharedResourceSource'
import { resolveBatchTarget } from '../stores/job/actions/selectionModeState'
import { useJobStore } from '../stores/jobStore'
import type { JobState } from '../stores/job/state'
import { useUiStore } from '../stores/uiStore'
import { toErrorMessage } from '../lib/queryError'
import { packageNameForCreation } from '../components/packages/packageName'

export type PackageAttempt = {
  fingerprint: string
  idempotencyKey: string
}

export type PackageCreationResult = Awaited<
  ReturnType<JobState['batchPackage']>
>

export async function createReleasePackage(
  workspaceId: string | undefined,
  attempt: { current: PackageAttempt | null },
  batchPackage: JobState['batchPackage'],
  onCreated: (result: PackageCreationResult) => void,
  name?: string
) {
  if (!workspaceId) return
  const creationName = packageNameForCreation(name)
  let manifest
  try {
    manifest = await fetchWorkspaceReleaseManifest(workspaceId)
  } catch (error) {
    useUiStore
      .getState()
      .showToast(`发布清单读取失败：${toErrorMessage(error)}`, 'error')
    return
  }
  const target = resolveBatchTarget(useJobStore.getState())
  if (!target) return
  const fingerprint = JSON.stringify({
    workspaceId,
    target,
    manifestHash: manifest.manifest_hash,
    manifestRevision: manifest.revision,
    name:
      creationName === undefined ? { default: true } : { value: creationName },
  })
  if (attempt.current?.fingerprint !== fingerprint) {
    attempt.current = {
      fingerprint,
      idempotencyKey: newSubmissionKey(),
    }
  }
  const result = await batchPackage(workspaceId, {
    idempotencyKey: attempt.current.idempotencyKey,
    expectedReleaseManifestHash: manifest.manifest_hash,
    expectedReleaseManifestRevision: manifest.revision,
    ...(creationName !== undefined ? { name: creationName } : {}),
  })
  attempt.current = null
  onCreated(result)
  return result
}
