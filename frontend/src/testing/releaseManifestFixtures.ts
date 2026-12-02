import type { WorkspaceReleaseManifest } from '../api/workspaceReleaseManifest'

export function makeReleaseManifest(
  overrides: Partial<WorkspaceReleaseManifest> = {}
): WorkspaceReleaseManifest {
  return {
    workspace_id: 'ws1',
    revision: 1,
    artifact_names: ['a.json'],
    manifest_hash: '0'.repeat(64),
    created_by: 'u1',
    created_at: '2026-11-26T00:00:00Z',
    ...overrides,
  }
}
