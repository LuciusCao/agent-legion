import { afterEach, describe, expect, it, vi } from 'vitest'
import {
  cancelStudioActionRequest,
  confirmStudioActionRequest,
  fetchStudioAccessibleWorkspaces,
  fetchStudioActionRequest,
  fetchStudioExpansionItems,
  type StudioActionRequest,
} from './studioAgentWorkspace'
import { fetchStudioTargetAuthoringSnapshot } from './studioAgentAuthoring'
import { makeStudioActionRequest } from '../testing/studioAgentWorkspaceFixtures'

const originalFetch = global.fetch

afterEach(() => {
  global.fetch = originalFetch
  vi.useRealTimers()
})

function response(payload: unknown) {
  return {
    ok: true,
    status: 200,
    json: () => Promise.resolve(payload),
    text: () => Promise.resolve(JSON.stringify(payload)),
  } as Response
}

describe('studio agent workspace API', () => {
  it('reads discovery, request and bounded items through full-session routes', async () => {
    const fetchMock = vi.fn().mockImplementation((url: string) => {
      if (url.includes('accessible-workspaces')) {
        return Promise.resolve(
          response({ home_workspace_id: 'home', workspaces: [] })
        )
      }
      if (url.includes('/items?')) {
        return Promise.resolve(
          response({ items: [], total: 0, next_cursor: null })
        )
      }
      return Promise.resolve(response({ request: makeStudioActionRequest() }))
    })
    global.fetch = fetchMock

    await fetchStudioAccessibleWorkspaces('home 1')
    await fetchStudioAccessibleWorkspaces('home 1', undefined, 'session/1')
    await fetchStudioActionRequest('home 1', 'request/1')
    await fetchStudioExpansionItems('home 1', 'target/2', 'run/3', {
      cursor: 3,
      limit: 3,
    })

    expect(fetchMock.mock.calls.map(([url]) => url)).toEqual([
      '/api/workspaces/home%201/studio-chat/accessible-workspaces',
      '/api/workspaces/home%201/studio-chat/accessible-workspaces?session_id=session%2F1',
      '/api/workspaces/home%201/studio-chat/action-requests/request%2F1',
      '/api/workspaces/home%201/studio-chat/target-workspaces/target%2F2/runs/run%2F3/items?cursor=3&limit=3',
    ])
  })

  it('reads all five current authoring snapshots through full-session routes', async () => {
    const fetchMock = vi.fn().mockImplementation((url: string) => {
      if (url.endsWith('/workflow/draft')) {
        return Promise.resolve(
          response({ definition_yaml: null, generation: 0 })
        )
      }
      if (url.endsWith('/workflow/active')) {
        return Promise.resolve(
          response({ state: 'empty', definition_yaml: null })
        )
      }
      if (url.endsWith('/code')) {
        return Promise.resolve(
          response({ origin: 'none', code: '', has_draft: false })
        )
      }
      if (url.endsWith('/skill-version-preview')) {
        return Promise.resolve(
          response({
            skill: {
              key: 'target/2/review',
              ref: 'HEAD',
              commit: 'c',
              available: true,
            },
            effective_files: [{ path: 'SKILL.md', content: '# new' }],
            synced_paths: ['references/shared.md'],
          })
        )
      }
      return Promise.resolve(
        response({
          workspace_id: 'target/2',
          files: [],
          snapshot_hash: 'd'.repeat(64),
          snapshot_generation: 0,
        })
      )
    })
    global.fetch = fetchMock
    const actions: StudioActionRequest['action'][] = [
      {
        kind: 'workflow_draft_save',
        definition_yaml: 'key: flow',
        expected_base_generation: 0,
      },
      {
        kind: 'node_code_draft_save',
        node_key: 'review/node',
        code: '',
        expected_draft_hash: null,
      },
      {
        kind: 'node_prompt_save',
        node_key: 'review/node',
        prompt: 'new',
        expected_base_generation: 0,
      },
      {
        kind: 'skill_version_save',
        skill_key: 'target/2/review',
        files: [{ path: 'SKILL.md', content: '# new' }],
        new_tag: 'v2',
        message: 'message',
        expected_head: 'c'.repeat(40),
      },
      {
        kind: 'shared_materials_save',
        files: [{ path: 'map.json', content: '{}' }],
        expected_snapshot_hash: 'd'.repeat(64),
        expected_snapshot_generation: 0,
      },
    ]

    for (const action of actions) {
      const result = await fetchStudioTargetAuthoringSnapshot(
        'home 1',
        makeStudioActionRequest({ target_workspace_id: 'target/2' }, action)
      )
      expect(result.kind).toBe(action.kind)
      if (result.kind === 'skill_version_save') {
        expect(result.effective_files).toEqual([
          { path: 'SKILL.md', content: '# new' },
        ])
        expect(result.synced_paths).toEqual(['references/shared.md'])
      }
    }

    const prefix =
      '/api/workspaces/home%201/studio-chat/target-workspaces/target%2F2'
    expect(fetchMock.mock.calls.map(([url]) => url)).toEqual([
      `${prefix}/workflow/draft`,
      `${prefix}/workflow/active`,
      `${prefix}/nodes/review%2Fnode/code`,
      `${prefix}/workflow/draft`,
      `${prefix}/workflow/active`,
      `${prefix}/action-requests/sar-1/skill-version-preview`,
      `${prefix}/skills-shared`,
    ])
  })

  it('binds confirm and cancel to the server hash and version without inventing writes', async () => {
    vi.useFakeTimers()
    const payload = { request: makeStudioActionRequest() }
    const fetchMock = vi.fn().mockResolvedValue(response(payload))
    global.fetch = fetchMock
    const request = makeStudioActionRequest()

    await confirmStudioActionRequest(request, 'confirmation-1')
    await cancelStudioActionRequest(request)

    expect(fetchMock).toHaveBeenNthCalledWith(
      1,
      '/api/studio-agent/action-requests/sar-1/confirm',
      expect.objectContaining({
        method: 'POST',
        body: JSON.stringify({
          expected_payload_hash: request.payload_hash,
          expected_version: 1,
          confirmation_key: 'confirmation-1',
        }),
      })
    )
    expect(fetchMock).toHaveBeenNthCalledWith(
      2,
      '/api/studio-agent/action-requests/sar-1/cancel',
      expect.objectContaining({
        method: 'POST',
        body: JSON.stringify({
          expected_payload_hash: request.payload_hash,
          expected_version: 1,
        }),
      })
    )
    expect(vi.getTimerCount()).toBe(0)
  })
})
