import { describe, expect, it } from 'vitest'
import { makeStudioActionRequest } from '../../../testing/studioAgentWorkspaceFixtures'
import type { StudioActionRequest } from '../../../api/studioAgentWorkspace'
import {
  buildNodeCodePublishChangeModel,
  isStudioNodeCodePublishRequest,
  studioNodeCodePublishResult,
  validStudioNodeCodePublishResult,
  type StudioNodeCodePublishRequest,
  type StudioNodeCodePublishSnapshot,
} from './studioAgentNodeCodePublishChanges'

const EXPECTED_HASH = 'd'.repeat(64)
const ACTIVE_HASH = 'a'.repeat(64)
const BEFORE = 'def run(ctx):\n    return {"version": "current"}\n'
const AFTER = 'def run(ctx):\n    return {"version": "agent"}\n'

function request(
  overrides: Partial<StudioActionRequest> = {},
  action: Partial<StudioNodeCodePublishRequest['action']> = {}
): StudioNodeCodePublishRequest {
  const value = makeStudioActionRequest(overrides, {
    kind: 'node_code_publish',
    node_key: 'transform',
    expected_draft_hash: EXPECTED_HASH,
    expected_capability: 'text.normalize',
    ...action,
  })
  if (!isStudioNodeCodePublishRequest(value))
    throw new Error('Expected publish request')
  return value
}

function snapshot({
  code = {},
  node = {},
  nodes,
}: {
  code?: Partial<StudioNodeCodePublishSnapshot['code']>
  node?: { key?: string; node_type?: string; capability?: string }
  nodes?: StudioNodeCodePublishSnapshot['active']['workflow'] extends infer T
    ? T extends { nodes: infer N }
      ? N
      : never
    : never
} = {}): StudioNodeCodePublishSnapshot {
  return {
    kind: 'node_code_publish',
    code: {
      origin: 'custom',
      code: BEFORE,
      version: 3,
      code_hash: ACTIVE_HASH,
      has_draft: true,
      draft_code: AFTER,
      draft_version: 4,
      draft_code_hash: EXPECTED_HASH,
      max_code_bytes: 65536,
      ...code,
    },
    active: {
      state: 'active',
      definition_yaml: 'schema_version: 2\n',
      workflow: {
        key: 'target',
        label: 'Target',
        intake: { modes: [] },
        edges: [],
        nodes: nodes ?? [
          {
            key: 'transform',
            label: 'Transform',
            node_type: 'code',
            capability: 'text.normalize',
            after: [],
            inputs: [],
            outputs: [],
            ...node,
          },
        ],
      },
    },
  }
}

describe('node code publish change model', () => {
  it('diffs the active code against only the expected draft and checks the active code node', () => {
    const model = buildNodeCodePublishChangeModel(request(), snapshot())
    expect(model.current).toBe(true)
    expect(model.changes).toEqual([
      expect.objectContaining({
        before: BEFORE,
        after: AFTER,
        status: 'modified',
      }),
    ])
    expect(model.currentLabel).toContain('当前生效 v3')
    expect(model.currentLabel).toContain('待发布草稿 v4')
    expect(model.context.join('\n')).toContain(EXPECTED_HASH)
    expect(model.impact).toContain('不会发布 Workflow 或其他节点')
  })

  it('accepts an explicitly empty capability only when the active node also has an empty capability', () => {
    const capless = request({}, { expected_capability: '' })
    expect(
      buildNodeCodePublishChangeModel(
        capless,
        snapshot({ node: { capability: '' } })
      ).current
    ).toBe(true)
    expect(buildNodeCodePublishChangeModel(capless, snapshot()).current).toBe(
      false
    )
  })

  it.each([
    {
      name: 'replaced draft',
      value: snapshot({
        code: { draft_code_hash: 'e'.repeat(64), draft_code: 'REPLACEMENT' },
      }),
      issue: '原草稿已不存在或已被另一份草稿替换',
      hasDiff: false,
    },
    {
      name: 'missing draft',
      value: snapshot({
        code: {
          has_draft: false,
          draft_code: null,
          draft_code_hash: null,
          draft_version: null,
        },
      }),
      issue: '原草稿已不存在或已被另一份草稿替换',
      hasDiff: false,
    },
    {
      name: 'changed capability',
      value: snapshot({ node: { capability: 'text.other' } }),
      issue: 'capability 已变化',
      hasDiff: true,
    },
    {
      name: 'changed node type',
      value: snapshot({ node: { node_type: 'agent' } }),
      issue: '不再是 code',
      hasDiff: true,
    },
    {
      name: 'deleted node',
      value: snapshot({ nodes: [] }),
      issue: '不存在这个节点',
      hasDiff: true,
    },
  ])(
    'marks $name stale without substituting current content',
    ({ value, issue, hasDiff }) => {
      const model = buildNodeCodePublishChangeModel(request(), value)
      expect(model.current).toBe(false)
      if (hasDiff) {
        expect(model.changes).toHaveLength(1)
        expect(model.changes[0].after).toBe(AFTER)
      } else {
        expect(model.changes).toEqual([])
        expect(model.emptyMessage).toContain('不展示代码差异')
      }
      expect(model.context.join('\n')).toContain(issue)
      expect(JSON.stringify(model)).not.toContain('REPLACEMENT')
    }
  )

  it('fails closed if the matching draft hash has no readable draft text', () => {
    const model = buildNodeCodePublishChangeModel(
      request(),
      snapshot({ code: { draft_code: null } })
    )
    expect(model.current).toBe(false)
    expect(model.changes).toEqual([])
  })

  it('keeps the acceptance result after later publishes and hides an unrecoverable historical diff', () => {
    const confirmed = request({
      status: 'confirmed',
      result: {
        node_key: 'transform',
        node_code_version: 4,
        node_code_hash: EXPECTED_HASH,
      },
    })
    const current = snapshot({
      code: {
        code: 'def run(ctx):\n    return {"version": "third-party"}\n',
        version: 99,
        code_hash: 'f'.repeat(64),
        has_draft: false,
        draft_code: null,
        draft_code_hash: null,
        draft_version: null,
      },
    })
    const model = buildNodeCodePublishChangeModel(confirmed, current)
    expect(studioNodeCodePublishResult(confirmed)).toEqual({
      nodeKey: 'transform',
      version: 4,
      hash: EXPECTED_HASH,
    })
    expect(model.currentLabel).toContain('transform v4')
    expect(model.context.join('\n')).toContain(EXPECTED_HASH)
    expect(model.context.join('\n')).not.toContain('v99')
    expect(model.changes).toEqual([])
    expect(model.emptyMessage).toContain('历史发布前代码不可重建')
    expect(JSON.stringify(model)).not.toContain('third-party')
  })

  it('uses a confirming acceptance without requiring a draft or fabricating a diff', () => {
    const accepted = request({
      status: 'confirming',
      result: {
        node_key: 'transform',
        node_code_version: 4,
        node_code_hash: EXPECTED_HASH,
      },
    })
    const current = snapshot({
      code: {
        code: 'THIRD_PARTY_CURRENT_CODE',
        version: 99,
        code_hash: 'f'.repeat(64),
        has_draft: false,
        draft_code: null,
        draft_code_hash: null,
        draft_version: null,
      },
    })
    const model = buildNodeCodePublishChangeModel(accepted, current)
    expect(studioNodeCodePublishResult(accepted)).toEqual({
      nodeKey: 'transform',
      version: 4,
      hash: EXPECTED_HASH,
    })
    expect(model.current).toBe(true)
    expect(model.currentLabel).toContain('transform v4')
    expect(model.changes).toEqual([])
    expect(JSON.stringify(model)).not.toContain('THIRD_PARTY_CURRENT_CODE')
    expect(JSON.stringify(model)).not.toContain('v99')
  })

  it.each(['pending', 'cancelled', 'expired'] as const)(
    'does not treat a result outside confirmed/confirming as an acceptance',
    (status) => {
      expect(
        studioNodeCodePublishResult(
          request({
            status,
            result: {
              node_key: 'transform',
              node_code_version: 4,
              node_code_hash: EXPECTED_HASH,
            },
          })
        )
      ).toBeNull()
    }
  )

  it.each([
    null,
    {},
    {
      node_key: 'other',
      node_code_version: 4,
      node_code_hash: EXPECTED_HASH,
    },
    {
      node_key: 'transform',
      node_code_version: 4,
      node_code_hash: 'f'.repeat(64),
    },
    {
      node_key: 'transform',
      node_code_version: 0,
      node_code_hash: EXPECTED_HASH,
    },
    {
      node_key: 'transform',
      node_code_version: 4,
      node_code_hash: EXPECTED_HASH,
      run_id: 'unrelated-effect',
    },
    {
      node_key: 'transform',
      node_code_version: 4,
      node_code_hash: EXPECTED_HASH,
      unexpected: true,
    },
    {
      node_key: 'transform',
      node_code_version: 4,
      node_code_hash: EXPECTED_HASH,
      unexpected: null,
    },
  ])(
    'rejects an acceptance result that is not the original publication',
    (result) => {
      expect(validStudioNodeCodePublishResult(request().action, result)).toBe(
        false
      )
      expect(
        studioNodeCodePublishResult(
          request({ status: 'confirmed', result: result as never })
        )
      ).toBeNull()
    }
  )

  it('allows generic transport fields only when they are null', () => {
    expect(
      validStudioNodeCodePublishResult(request().action, {
        node_key: 'transform',
        node_code_version: 4,
        node_code_hash: EXPECTED_HASH,
        operation_id: null,
        run_id: null,
        workflow_generation: null,
      })
    ).toBe(true)
  })
})
