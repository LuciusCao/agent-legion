import type { StudioActionRequest } from '../api/studioAgentWorkspace'

const HASH_A = 'a'.repeat(64)
const HASH_B = 'b'.repeat(64)

export function makeStudioActionRequest(
  overrides: Partial<StudioActionRequest> = {},
  action?: StudioActionRequest['action']
): StudioActionRequest {
  return {
    id: 'sar-1',
    target_workspace_id: 'target',
    action: action ?? {
      kind: 'package_share_create',
      source_workspace_id: 'home',
      source_package_id: 12,
      expected_package_manifest_hash: HASH_B,
    },
    status: 'pending',
    version: 1,
    requested_by: 'user-1',
    confirmed_by: null,
    payload_hash: HASH_A,
    result: null,
    created_at: '2026-11-29T08:00:00Z',
    expires_at: '2026-11-29T09:00:00Z',
    resolved_at: null,
    ...overrides,
  }
}

export function makeRunCreateRequest(
  overrides: Partial<StudioActionRequest> = {}
): StudioActionRequest {
  return makeStudioActionRequest(overrides, {
    kind: 'run_create',
    items: [{ type: 'text', filename: 'one.txt', content: 'one' }],
  })
}

export function makeRunResumeRequest(
  overrides: Partial<StudioActionRequest> = {}
): StudioActionRequest {
  return makeStudioActionRequest(overrides, {
    kind: 'run_expansion_resume',
    run_id: 'run-1',
    planning_content_hash: HASH_B,
    items_total: 6,
  })
}

export const STUDIO_WORKSPACES = {
  home_workspace_id: 'home',
  workspaces: [
    { id: 'home', name: '产品资料中心', effective_role: 'editor' as const },
    { id: 'target', name: '区域运营', effective_role: 'editor' as const },
    { id: 'library', name: '公共模板库', effective_role: 'viewer' as const },
  ],
}
