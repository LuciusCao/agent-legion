import { afterEach, describe, expect, it, vi } from 'vitest'
import {
  fetchWorkspaceDag,
  fetchWorkspaceReleaseManifest,
  releaseManifestConflict,
  updateWorkspaceReleaseManifest,
  type WorkspaceReleaseManifest,
} from './workspaceReleaseManifest'

const originalFetch = global.fetch

const manifest: WorkspaceReleaseManifest = {
  workspace_id: 'ws /1',
  revision: 3,
  artifact_names: ['a.json'],
  manifest_hash: '0'.repeat(64),
  created_by: 'u1',
  created_at: '2026-11-26T00:00:00Z',
}

afterEach(() => {
  global.fetch = originalFetch
  vi.restoreAllMocks()
})

function mockFetchJson(response: unknown) {
  return vi.fn().mockResolvedValue({
    ok: true,
    status: 200,
    json: () => Promise.resolve(response),
    text: () => Promise.resolve(JSON.stringify(response)),
  } as Response)
}

describe('workspace release manifest api', () => {
  it('reads the workspace-scoped endpoint with an encoded id', async () => {
    const fetchMock = mockFetchJson(manifest)
    global.fetch = fetchMock

    await expect(fetchWorkspaceReleaseManifest('ws /1')).resolves.toEqual(
      manifest
    )
    expect(fetchMock).toHaveBeenCalledWith(
      '/api/workspaces/ws%20%2F1/release-manifest',
      expect.objectContaining({ cache: 'no-store' })
    )
  })

  it('reads the member-readable DAG fallback on the workspace path', async () => {
    const dag = { workflow: { key: 'ws /1', label: 'Workflow' }, nodes: [] }
    const fetchMock = mockFetchJson(dag)
    global.fetch = fetchMock

    await expect(fetchWorkspaceDag('ws /1')).resolves.toEqual(dag)
    expect(fetchMock).toHaveBeenCalledWith(
      '/api/workspaces/ws%20%2F1/dag',
      expect.objectContaining({ cache: 'no-store' })
    )
  })

  it('puts the full artifact list and expected revision', async () => {
    const fetchMock = mockFetchJson(manifest)
    global.fetch = fetchMock
    const input = { artifact_names: ['a.json', 'b.json'], expected_revision: 2 }

    await expect(
      updateWorkspaceReleaseManifest('ws /1', input)
    ).resolves.toEqual(manifest)
    expect(fetchMock).toHaveBeenCalledWith(
      '/api/workspaces/ws%20%2F1/release-manifest',
      expect.objectContaining({ method: 'PUT', body: JSON.stringify(input) })
    )
  })

  it('extracts only well-formed 409 current manifests', () => {
    expect(
      releaseManifestConflict({
        status: 409,
        detail: { current_manifest: manifest },
      })
    ).toBe(manifest)
    expect(
      releaseManifestConflict({ status: 409, detail: { message: 'stale' } })
    ).toBeNull()
    expect(
      releaseManifestConflict({
        status: 409,
        detail: { current_manifest: { ...manifest, artifact_names: [1] } },
      })
    ).toBeNull()
    expect(releaseManifestConflict(new Error('network'))).toBeNull()
  })
})
