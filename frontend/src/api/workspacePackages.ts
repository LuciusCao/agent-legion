import type {
  WorkspacePackageDeleteResponse,
  WorkspacePackageUpdate,
  WorkspacePackageUpdateResponse,
  WorkspacePackagesQuery,
  WorkspacePackagesResponse,
} from '../types/packageTypes'
import { api } from './core'

export async function deleteWorkspacePackage(
  workspaceId: string,
  packageId: number
): Promise<WorkspacePackageDeleteResponse> {
  return api(
    `/api/workspaces/${encodeURIComponent(workspaceId)}/packages/${packageId}`,
    { method: 'DELETE' }
  )
}

export async function updateWorkspacePackage(
  workspaceId: string,
  packageId: number,
  body: WorkspacePackageUpdate
): Promise<WorkspacePackageUpdateResponse> {
  return api(
    `/api/workspaces/${encodeURIComponent(workspaceId)}/packages/${packageId}`,
    {
      method: 'PATCH',
      body: JSON.stringify(body),
    }
  )
}

export async function fetchWorkspacePackages(
  workspaceId: string,
  options?: WorkspacePackagesQuery,
  signal?: AbortSignal
): Promise<WorkspacePackagesResponse> {
  const query = new URLSearchParams()
  if (options?.q) query.set('q', options.q)
  if (options?.limit !== undefined) query.set('limit', String(options.limit))
  if (options?.cursor) query.set('cursor', options.cursor)
  const suffix = query.size > 0 ? `?${query}` : ''
  return api(
    `/api/workspaces/${encodeURIComponent(workspaceId)}/packages${suffix}`,
    { signal }
  )
}
