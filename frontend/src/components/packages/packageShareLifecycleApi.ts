import { api } from '../../api/core'
import type {
  PackageShareLifecycleOperation,
  PackageShareLifecycleOperationResponse,
  PackageShareTargetsResponse,
} from '../../api/packageShares'

const endpoint = (workspaceId: string, packageId: number) =>
  `/api/workspaces/${encodeURIComponent(workspaceId)}/packages/${packageId}`

export function fetchPackageShareTargets(
  workspaceId: string,
  packageId: number,
  signal?: AbortSignal
): Promise<PackageShareTargetsResponse> {
  return api(`${endpoint(workspaceId, packageId)}/share-targets`, { signal })
}

export function createPackageShareRevokeOperation(
  workspaceId: string,
  packageId: number,
  targetWorkspaceId: string,
  options: {
    expectedGeneration: number
    idempotencyKey: string
    ttlSeconds?: number
  }
): Promise<PackageShareLifecycleOperationResponse> {
  return api(
    `${endpoint(workspaceId, packageId)}/share-targets/${encodeURIComponent(targetWorkspaceId)}/revoke-operations`,
    {
      method: 'POST',
      body: JSON.stringify({
        expected_generation: options.expectedGeneration,
        idempotency_key: options.idempotencyKey,
        ttl_seconds: options.ttlSeconds ?? 300,
      }),
    }
  )
}

export function confirmPackageShareRevokeOperation(
  workspaceId: string,
  packageId: number,
  operation: PackageShareLifecycleOperation,
  confirmationKey: string
): Promise<PackageShareLifecycleOperationResponse> {
  return api(
    `${endpoint(workspaceId, packageId)}/share-target-operations/${encodeURIComponent(operation.id)}/confirm`,
    {
      method: 'POST',
      body: JSON.stringify({
        expected_payload_hash: operation.payload_hash,
        expected_version: operation.version,
        confirmation_key: confirmationKey,
      }),
    }
  )
}
