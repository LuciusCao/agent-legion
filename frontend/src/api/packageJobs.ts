import { api } from './core'
import { BULK_REQUEST_TIMEOUT } from './requestTimeout'
import { targetBody, type BatchJobTarget } from './batchTarget'
import type { BatchOpMaybeAccepted } from './jobBatchOperationsApi'
import type { WorkspacePackageResult } from '../types/jobTypes'

export type PackageJobsOptions = {
  idempotencyKey?: string
  expectedReleaseManifestHash?: string
  expectedReleaseManifestRevision?: number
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
      }),
      timeoutMs: BULK_REQUEST_TIMEOUT,
    }
  )
}
