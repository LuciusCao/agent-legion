import { QueryClient } from '@tanstack/react-query'
import { describe, expect, it, vi } from 'vitest'
import { makeStudioActionRequest } from '../../../testing/studioAgentWorkspaceFixtures'
import type { StudioActionRequest } from '../../../api/studioAgentWorkspace'
import { invalidateStudioAuthoringActionQueries } from './studioActionInvalidation'
import { STUDIO_NODE_CODE_DRAFT_SAVED_EVENT } from './studioNodeCodeEvents'

const PUBLISH_ACTION = {
  kind: 'node_code_publish',
  node_key: 'review',
  expected_draft_hash: 'd'.repeat(64),
  expected_capability: 'review.code',
} as const

function notificationSpy(
  overrides: Partial<StudioActionRequest> = {},
  action: StudioActionRequest['action'] = PUBLISH_ACTION
) {
  const listener = vi.fn()
  window.addEventListener(STUDIO_NODE_CODE_DRAFT_SAVED_EVENT, listener)
  invalidateStudioAuthoringActionQueries(
    new QueryClient(),
    makeStudioActionRequest(overrides, action)
  )
  window.removeEventListener(STUDIO_NODE_CODE_DRAFT_SAVED_EVENT, listener)
  return listener
}

function invalidationSpy(action: StudioActionRequest['action']) {
  const queryClient = new QueryClient()
  const spy = vi.spyOn(queryClient, 'invalidateQueries')
  invalidateStudioAuthoringActionQueries(
    queryClient,
    makeStudioActionRequest({}, action)
  )
  return spy
}

describe('target-authoring confirmation invalidation', () => {
  it.each(['workflow_draft_save', 'node_prompt_save'] as const)(
    'refreshes only the target Workflow editor for %s',
    (kind) => {
      const action =
        kind === 'workflow_draft_save'
          ? {
              kind,
              definition_yaml: 'key: flow',
              expected_base_generation: 0,
            }
          : {
              kind,
              node_key: 'review',
              prompt: 'new',
              expected_base_generation: 0,
            }
      const spy = invalidationSpy(action)

      expect(spy).toHaveBeenCalledWith({
        queryKey: ['workflowStudioData', 'target'],
      })
      expect(spy).toHaveBeenCalledWith({
        queryKey: ['workflowStudioDraft', 'target'],
      })
      expect(spy).toHaveBeenCalledTimes(2)
      expect(spy).not.toHaveBeenCalledWith({
        queryKey: ['workflowStudioDraft', 'home'],
      })
    }
  )

  it('refreshes only the changed Skill and target across refs', () => {
    const spy = invalidationSpy({
      kind: 'skill_version_save',
      skill_key: 'target/review',
      files: [{ path: 'README.md', content: 'new' }],
      new_tag: 'v2',
      message: 'message',
      expected_head: 'c'.repeat(40),
    })

    expect(spy).toHaveBeenCalledWith({
      queryKey: ['studioSkillDetail', 'target/review', 'target'],
    })
    expect(spy).toHaveBeenCalledTimes(1)
    expect(spy).not.toHaveBeenCalledWith({ queryKey: ['studioSkillDetail'] })
  })

  it('refreshes shared listing and open file reads only for the target', () => {
    const spy = invalidationSpy({
      kind: 'shared_materials_save',
      files: [{ path: 'map.json', content: '{}' }],
      expected_snapshot_hash: 'd'.repeat(64),
      expected_snapshot_generation: 0,
    })

    expect(spy).toHaveBeenCalledWith({
      queryKey: ['workspaceSharedMaterials', 'target'],
    })
    expect(spy).toHaveBeenCalledWith({
      queryKey: ['workspaceSharedMaterialFile', 'target'],
    })
    expect(spy).toHaveBeenCalledTimes(2)
  })

  it('notifies the code consumer only for a confirmed publish', () => {
    const listener = notificationSpy({ status: 'confirmed' })
    expect(listener).toHaveBeenCalledTimes(1)
    expect(listener.mock.calls[0][0].detail).toEqual({
      workspaceId: 'target',
      nodeKey: 'review',
    })
  })

  it.each(['pending', 'cancelled', 'expired'] as const)(
    'does not notify the code consumer for a %s publish',
    (status) => {
      expect(notificationSpy({ status })).not.toHaveBeenCalled()
    }
  )

  it('does not notify the code consumer for another confirmed kind', () => {
    expect(
      notificationSpy(
        { status: 'confirmed' },
        {
          kind: 'run_create',
          items: [{ type: 'text', filename: 'one.txt', content: 'one' }],
        }
      )
    ).not.toHaveBeenCalled()
  })

  it('does not invent query invalidation for code or legacy actions', () => {
    const code = invalidationSpy({
      kind: 'node_code_draft_save',
      node_key: 'review',
      code: 'new',
      expected_draft_hash: null,
    })
    const run = invalidationSpy({
      kind: 'run_create',
      items: [{ type: 'text', filename: 'one.txt', content: 'one' }],
    })

    expect(code).not.toHaveBeenCalled()
    expect(run).not.toHaveBeenCalled()
  })
})
