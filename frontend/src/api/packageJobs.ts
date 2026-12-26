import type { components } from '../generated/api'
import { api } from './core'
import { BULK_REQUEST_TIMEOUT } from './requestTimeout'
import { targetBody, type BatchJobTarget } from './batchTarget'
import type { BatchOpMaybeAccepted } from './jobBatchOperationsApi'
import type { WorkspacePackageResult } from '../types/jobTypes'

export type PackageJobsOptions = {
  idempotencyKey?: string
  expectedReleaseManifestHash?: string
  expectedReleaseManifestRevision?: number
  name?: components['schemas']['WorkspacePackageRequest']['name']
}

export async function packageJobs(
  workspaceId: string,
  target: BatchJobTarget,
  options?: PackageJobsOptions
): Promise<BatchOpMaybeAccepted<WorkspacePackageResult>> {
  return api<BatchOpMaybeAccepted<WorkspacePackageResult>>(
    `/api/workspaces/${encodeURIComponent(workspaceId)}/jobs/package`,
    {
      method: 'POST',
      body: JSON.stringify({
        ...targetBody(target),
        ...(options?.idempotencyKey
          ? { idempotency_key: options.idempotencyKey }
          : {}),
        ...(options?.expectedReleaseManifestHash
          ? {
              expected_release_manifest_hash:
                options.expectedReleaseManifestHash,
            }
          : {}),
        ...(options?.expectedReleaseManifestRevision !== undefined
          ? {
              expected_release_manifest_revision:
                options.expectedReleaseManifestRevision,
            }
          : {}),
        ...(options?.name !== undefined ? { name: options.name } : {}),
      }),
      timeoutMs: BULK_REQUEST_TIMEOUT,
    }
  )
}
