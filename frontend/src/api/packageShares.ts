import type { components } from '../generated/api'
import { api } from './core'
import { BULK_REQUEST_TIMEOUT } from './requestTimeout'

type ApiSchemas = components['schemas']

export type PackageShare = ApiSchemas['PackageShareReceipt']
export type PackageShareResponse = ApiSchemas['PackageShareResponse']
export type PackageShareTarget = ApiSchemas['PackageShareTargetRecord']
export type PackageShareTargetsResponse =
  ApiSchemas['PackageShareTargetsResponse']
export type PackageShareLifecycleOperation =
  ApiSchemas['PackageShareLifecycleOperationRecord']
export type PackageShareLifecycleOperationResponse =
  ApiSchemas['PackageShareLifecycleOperationResponse']
export type MaterialBundleResponse = ApiSchemas['MaterialBundleResponse']

export type PackageShareTargetConfirmation = {
  jobCount: number
  fileCount: number
}

export class PackageShareTargetMissingError extends Error {
  constructor() {
    super('目标 Workspace 中此次分享的输入已不存在')
    this.name = 'PackageShareTargetMissingError'
  }
}

const endpoint = (workspaceId: string, packageId: number) =>
  `/api/workspaces/${encodeURIComponent(workspaceId)}/packages/${packageId}/shares`

export {
  confirmPackageShareRevokeOperation,
  createPackageShareRevokeOperation,
  fetchPackageShareTargets,
} from '../components/packages/packageShareLifecycleApi'

export function shareReleasePackage(
  workspaceId: string,
  packageId: number,
  targetWorkspaceId: string,
  idempotencyKey: string
): Promise<PackageShareResponse> {
  return api<PackageShareResponse>(endpoint(workspaceId, packageId), {
    method: 'POST',
    body: JSON.stringify({
      target_workspace_id: targetWorkspaceId,
      idempotency_key: idempotencyKey,
    }),
    timeoutMs: BULK_REQUEST_TIMEOUT,
  })
}

export function fetchPackageShare(
  workspaceId: string,
  packageId: number,
  shareId: string,
  signal?: AbortSignal
): Promise<PackageShareResponse> {
  return api<PackageShareResponse>(
    `${endpoint(workspaceId, packageId)}/${encodeURIComponent(shareId)}`,
    { signal }
  )
}

export async function confirmPackageShareTarget(
  targetWorkspaceId: string,
  share: PackageShare,
  signal?: AbortSignal
): Promise<PackageShareTargetConfirmation> {
  const bundles = share.bundles ?? []
  const received: Array<MaterialBundleResponse['bundle'] | null> = Array(
    bundles.length
  ).fill(null)
  const failures: unknown[] = []
  let nextIndex = 0
  const worker = async () => {
    while (nextIndex < bundles.length) {
      const index = nextIndex++
      const expected = bundles[index]
      try {
        const response = await api<MaterialBundleResponse>(
          `/api/workspaces/${encodeURIComponent(targetWorkspaceId)}/material-bundles/${encodeURIComponent(expected.id)}`,
          { signal }
        )
        if (
          response.bundle.file_count !== expected.file_count ||
          response.bundle.members?.some((member) => member.status !== 'ready')
        ) {
          throw new Error('目标输入数量或状态与分享回执不一致')
        }
        received[index] = response.bundle
      } catch (error) {
        failures.push(
          (error as { status?: unknown } | null)?.status === 404
            ? new PackageShareTargetMissingError()
            : error
        )
      }
    }
  }
  await Promise.all(
    Array.from({ length: Math.min(4, bundles.length) }, () => worker())
  )
  const hardFailure = failures.find(
    (error) => !(error instanceof PackageShareTargetMissingError)
  )
  if (hardFailure) throw hardFailure
  if (failures.length > 0) throw new PackageShareTargetMissingError()
  return {
    jobCount: new Set(bundles.map((bundle) => bundle.source_job_id)).size,
    fileCount: received.reduce(
      (total, bundle) => total + (bundle?.file_count ?? 0),
      0
    ),
  }
}
