import type { components } from '../generated/api'
import { api } from './core'

export type WorkspaceReleaseManifest =
  components['schemas']['WorkspaceReleaseManifestRecord']
export type WorkspaceReleaseManifestUpdate =
  components['schemas']['WorkspaceReleaseManifestUpdateRequest']
export type WorkspaceDag = components['schemas']['WorkspaceDagResponse']

const endpoint = (workspaceId: string) =>
  `/api/workspaces/${encodeURIComponent(workspaceId)}/release-manifest`

export function fetchWorkspaceReleaseManifest(
  workspaceId: string,
  signal?: AbortSignal
): Promise<WorkspaceReleaseManifest> {
  return api<WorkspaceReleaseManifest>(endpoint(workspaceId), { signal })
}

export function fetchWorkspaceDag(
  workspaceId: string,
  signal?: AbortSignal
): Promise<WorkspaceDag> {
  return api<WorkspaceDag>(
    `/api/workspaces/${encodeURIComponent(workspaceId)}/dag`,
    { signal }
  )
}

export function updateWorkspaceReleaseManifest(
  workspaceId: string,
  input: WorkspaceReleaseManifestUpdate
): Promise<WorkspaceReleaseManifest> {
  return api<WorkspaceReleaseManifest>(endpoint(workspaceId), {
    method: 'PUT',
    body: JSON.stringify(input),
  })
}

export function releaseManifestConflict(
  error: unknown
): WorkspaceReleaseManifest | null {
  const { status, detail } = (error ?? {}) as {
    status?: unknown
    detail?: unknown
  }
  if (status !== 409 || !detail || typeof detail !== 'object') return null
  const current = (detail as { current_manifest?: unknown }).current_manifest
  if (!current || typeof current !== 'object') return null
  const candidate = current as Partial<WorkspaceReleaseManifest>
  if (
    typeof candidate.workspace_id !== 'string' ||
    typeof candidate.revision !== 'number' ||
    !Array.isArray(candidate.artifact_names) ||
    !candidate.artifact_names.every((name) => typeof name === 'string')
  ) {
    return null
  }
  return current as WorkspaceReleaseManifest
}
