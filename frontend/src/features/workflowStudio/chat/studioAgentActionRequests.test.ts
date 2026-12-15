// @vitest-environment jsdom

import { beforeEach, describe, expect, it } from 'vitest'
import {
  actionConfirmationLabel,
  actionKindLabel,
  actionRequestFromToolCall,
  actionStatusLabel,
  requestPreview,
} from './studioAgentActionRequests'
import {
  ConfirmationIdentity,
  confirmationKeyFor,
} from './studioAgentConfirmationIdentity'
import {
  makeRunCreateRequest,
  makeRunResumeRequest,
  makeStudioActionRequest,
} from '../../../testing/studioAgentWorkspaceFixtures'
import type { ToolCallView } from './studioChatMessages'
import { actionToolName } from './studioAgentActionReceipt'
import type { StudioActionRequest } from '../../../api/studioAgentWorkspace'

function call(
  output: unknown,
  title?: string,
  status = 'completed'
): ToolCallView {
  const kind = (output as { request?: { action?: { kind?: unknown } } } | null)
    ?.request?.action?.kind
  return {
    toolCallId: 'call-1',
    title:
      title ??
      (typeof kind === 'string' ? actionToolName(kind) : undefined) ??
      'request_run_create',
    status,
    rawInput: null,
    outputText: typeof output === 'string' ? output : JSON.stringify(output),
  }
}

function memoryStorage(): Storage {
  const store = new Map<string, string>()
  return {
    get length() {
      return store.size
    },
    clear: () => store.clear(),
    getItem: (key) => store.get(key) ?? null,
    key: (index) => [...store.keys()][index] ?? null,
    removeItem: (key) => void store.delete(key),
    setItem: (key, value) => void store.set(key, String(value)),
  }
}

function installLocalStorageStub() {
  Object.defineProperty(window, 'localStorage', {
    configurable: true,
    value: memoryStorage(),
  })
}

function installWebLocksStub() {
  let queue = Promise.resolve()
  const request = (_name: string, callback: () => unknown) => {
    const result = queue.then(() => callback())
    queue = result.then(
      () => undefined,
      () => undefined
    )
    return result
  }
  Object.defineProperty(window.navigator, 'locks', {
    configurable: true,
    value: { request },
  })
}

function webLockManager(): LockManager {
  let queue = Promise.resolve()
  const request = <T>(
    _name: string,
    optionsOrCallback: LockOptions | LockGrantedCallback<T>,
    maybeCallback?: LockGrantedCallback<T>
  ): Promise<T> => {
    const callback =
      typeof optionsOrCallback === 'function'
        ? optionsOrCallback
        : maybeCallback!
    const result = queue.then(() => callback(null)) as Promise<T>
    queue = result.then(
      () => undefined,
      () => undefined
    )
    return result
  }
  return {
    request,
    query: async () => ({ held: [], pending: [] }),
  }
}

describe('studio agent action request model', () => {
  beforeEach(() => {
    installLocalStorageStub()
    installWebLocksStub()
    window.sessionStorage.clear()
    window.localStorage.clear()
  })

  it('parses only strict request receipts and keeps run gate bindings', () => {
    const request = makeRunResumeRequest()
    expect(actionRequestFromToolCall(call({ request }))?.action).toEqual(
      request.action
    )
    expect(
      actionRequestFromToolCall(call({ request: { id: 'forged' } }))
    ).toBeNull()
    expect(actionRequestFromToolCall(call('HTTP 403: denied'))).toBeNull()
    expect(requestPreview(request)).toEqual({
      runId: 'run-1',
      itemsTotal: 6,
      planningHash: 'b'.repeat(64),
      awaitingResume: true,
    })
  })

  it.each([
    {
      action: {
        kind: 'workflow_draft_save',
        definition_yaml: 'key: flow\nnodes: {}\nedges: []\n',
        expected_base_generation: 0,
      },
      title: '保存 Workflow 草稿',
      confirmation: '保存草稿',
    },
    {
      action: {
        kind: 'node_code_draft_save',
        node_key: 'review',
        code: 'def run(ctx):\n    return None\n',
        expected_draft_hash: null,
      },
      title: '保存节点代码草稿',
      confirmation: '保存草稿',
    },
    {
      action: {
        kind: 'node_prompt_save',
        node_key: 'review',
        prompt: '检查最新内容',
        prompt_mode: 'overwrite',
        expected_base_generation: 3,
      },
      title: '保存节点 Prompt 草稿',
      confirmation: '保存草稿',
    },
    {
      action: {
        kind: 'skill_version_save',
        skill_key: 'target/review',
        files: [{ path: 'SKILL.md', content: '# Review\n' }],
        new_tag: 'v2',
        message: '完善审核说明',
        expected_head: 'c'.repeat(40),
      },
      title: '保存 Skill 本地版本',
      confirmation: '保存本地版本',
    },
    {
      action: {
        kind: 'shared_materials_save',
        files: [{ path: 'map.json', content: '{"materials":[]}' }],
        expected_snapshot_hash: 'd'.repeat(64),
        expected_snapshot_generation: 2,
      },
      title: '保存共享参考文件',
      confirmation: '保存共享文件',
    },
  ] as const)(
    'parses $title MCP receipts',
    ({ action, title, confirmation }) => {
      const request = makeStudioActionRequest(
        {},
        action as StudioActionRequest['action']
      )
      expect(actionKindLabel(request)).toBe(title)
      expect(actionConfirmationLabel(request)).toBe(confirmation)
      expect(actionRequestFromToolCall(call({ request }))?.action).toEqual(
        action
      )
    }
  )

  it('uses Unicode code points for authoring field max lengths', () => {
    const base = {
      kind: 'skill_version_save',
      skill_key: 'target/review',
      files: [{ path: 'SKILL.md', content: '# Review\n' }],
      new_tag: 'v2',
      message: 'message',
      expected_head: 'c'.repeat(40),
    } satisfies StudioActionRequest['action']
    const variants: Array<
      [string, number, (value: string) => StudioActionRequest['action']]
    > = [
      [
        'path',
        512,
        (value) => ({
          ...base,
          files: [{ path: value, content: 'content' }],
        }),
      ],
      [
        'content',
        128 * 1024,
        (value) => ({
          ...base,
          files: [{ path: 'SKILL.md', content: value }],
        }),
      ],
      ['new_tag', 128, (value) => ({ ...base, new_tag: value })],
      ['message', 4096, (value) => ({ ...base, message: value })],
    ]

    for (const [field, limit, withValue] of variants) {
      for (const [count, valid] of [
        [limit, true],
        [limit + 1, false],
      ] as const) {
        const request = makeStudioActionRequest(
          {},
          withValue('\u{1F600}'.repeat(count))
        )
        const parsed = actionRequestFromToolCall(call({ request }))
        expect(parsed !== null, `${field} at ${count} code points`).toBe(valid)
      }
    }
  })

  it.each([
    {
      kind: 'workflow_draft_save',
      definition_yaml: ' ',
      expected_base_generation: 0,
    },
    {
      kind: 'node_code_draft_save',
      node_key: 'review',
      code: '',
      expected_draft_hash: 'not-a-hash',
    },
    {
      kind: 'node_prompt_save',
      node_key: 'review',
      prompt: '',
      expected_base_generation: -1,
    },
    {
      kind: 'skill_version_save',
      skill_key: 'target/review',
      files: [],
      new_tag: 'v2',
      message: 'message',
      expected_head: 'c'.repeat(40),
    },
    {
      kind: 'shared_materials_save',
      files: [{ path: 'map.json', content: '{}' }],
      expected_snapshot_hash: 'invalid',
      expected_snapshot_generation: 2,
    },
  ])('rejects malformed authoring receipts', (action) => {
    const request = makeStudioActionRequest(
      {},
      action as StudioActionRequest['action']
    )
    expect(actionRequestFromToolCall(call({ request }))).toBeNull()
  })

  it('rejects a valid receipt from the wrong tool identity', () => {
    const request = makeRunCreateRequest()
    expect(
      actionRequestFromToolCall(call({ request }, 'request_package_share'))
    ).toBeNull()
  })

  it.each(['failed', 'pending', 'in_progress'])(
    'rejects a receipt from a %s tool call',
    (status) => {
      const request = makeRunCreateRequest()
      expect(
        actionRequestFromToolCall(call({ request }, undefined, status))
      ).toBeNull()
    }
  )

  it('rejects unknown record fields and unknown authoring payload fields', () => {
    const request = makeRunCreateRequest() as unknown as Record<string, unknown>
    request.unexpected = 'not-in-the-contract'
    expect(actionRequestFromToolCall(call({ request }))).toBeNull()

    const actions: StudioActionRequest['action'][] = [
      {
        kind: 'workflow_draft_save',
        definition_yaml: 'key: flow',
        expected_base_generation: 0,
      },
      {
        kind: 'node_code_draft_save',
        node_key: 'review',
        code: '',
        expected_draft_hash: null,
      },
      {
        kind: 'node_prompt_save',
        node_key: 'review',
        prompt: 'new',
        expected_base_generation: 0,
      },
      {
        kind: 'skill_version_save',
        skill_key: 'target/review',
        files: [{ path: 'SKILL.md', content: '# Review' }],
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
      const authoring = makeStudioActionRequest({}, action)
      const toolCall = call({
        request: {
          ...authoring,
          action: { ...action, unexpected: true },
        },
      })
      expect(actionRequestFromToolCall(toolCall)).toBeNull()
    }
  })

  it('derives planning from the server receipt rather than a timer', () => {
    const request = makeRunCreateRequest({
      status: 'confirmed',
      result: {
        run_id: 'run-1',
        run_status: 'running',
        batch_status: 'awaiting_confirmation',
        items_total: 6,
      },
    })
    expect(requestPreview(request)?.awaitingResume).toBe(true)
    expect(actionStatusLabel(request)).toBe('待确认下一步')
    expect(makeStudioActionRequest().result).toBeNull()
  })

  it('reuses one confirmation idempotency key across reload-style reads', async () => {
    const first = await confirmationKeyFor('request-1')
    expect(await confirmationKeyFor('request-1')).toBe(first)
    expect(await confirmationKeyFor('request-2')).not.toBe(first)
  })

  it('restores and migrates confirmation identity after the original tab closes', async () => {
    const first = await confirmationKeyFor('request-persistent')
    window.sessionStorage.clear()
    expect(await confirmationKeyFor('request-persistent')).toBe(first)

    window.sessionStorage.setItem(
      'studio-agent-confirmation:request-legacy',
      'legacy-confirmation-key'
    )
    expect(await confirmationKeyFor('request-legacy')).toBe(
      'legacy-confirmation-key'
    )
    window.sessionStorage.clear()
    expect(await confirmationKeyFor('request-legacy')).toBe(
      'legacy-confirmation-key'
    )
  })

  it('serializes first allocation across two tabs', async () => {
    const key = 'studio-agent-confirmation:request-race'
    let uuid = 0
    window.crypto.randomUUID = () =>
      `key-${++uuid}` as ReturnType<typeof window.crypto.randomUUID>
    const read = window.localStorage.getItem
    let nested: Promise<string> | string | undefined
    let first = true
    window.localStorage.getItem = (name) => {
      const current = read.call(window.localStorage, name)
      if (name === key && first) {
        first = false
        nested = confirmationKeyFor('request-race')
      }
      return current
    }

    const outer = confirmationKeyFor('request-race')
    const outerKey = await outer
    const nestedKey = await nested

    expect(outerKey).toBe(nestedKey)
    expect(window.localStorage.getItem(key)).toBe(outerKey)
  })

  it('recovers the accepted key rather than a local or legacy replacement', async () => {
    window.localStorage.setItem(
      'studio-agent-confirmation:request-recovery',
      'local-replacement'
    )
    window.sessionStorage.setItem(
      'studio-agent-confirmation:request-recovery',
      'legacy-replacement'
    )
    expect(await confirmationKeyFor('request-recovery', 'accepted-key')).toBe(
      'accepted-key'
    )
  })

  it('fails closed when persistent reads or writes throw', async () => {
    const read = window.localStorage.getItem
    window.localStorage.getItem = () => {
      throw new DOMException('read denied', 'SecurityError')
    }
    await expect(confirmationKeyFor('request-read-failure')).rejects.toThrow(
      'confirmation identity unavailable'
    )
    expect(
      await confirmationKeyFor('request-read-failure', 'accepted-key')
    ).toBe('accepted-key')

    window.localStorage.getItem = read
    window.localStorage.setItem = () => {
      throw new DOMException('quota full', 'QuotaExceededError')
    }
    await expect(confirmationKeyFor('request-write-failure')).rejects.toThrow(
      'confirmation identity unavailable'
    )
    expect(
      await confirmationKeyFor('request-write-failure', 'accepted-key')
    ).toBe('accepted-key')
  })

  it('fails closed for new allocation without Web Locks', async () => {
    Object.defineProperty(window.navigator, 'locks', {
      configurable: true,
      value: undefined,
    })
    await expect(confirmationKeyFor('request-no-locks')).rejects.toThrow(
      'confirmation identity unavailable'
    )
    expect(await confirmationKeyFor('request-no-locks', 'accepted-key')).toBe(
      'accepted-key'
    )
  })

  it('serializes different legacy session keys before first confirmation', async () => {
    const key = 'studio-agent-confirmation:request-legacy-race'
    const localStorage = memoryStorage()
    const firstSession = memoryStorage()
    const secondSession = memoryStorage()
    firstSession.setItem(key, 'legacy-A')
    secondSession.setItem(key, 'legacy-B')
    const first = new ConfirmationIdentity({
      localStorage,
      sessionStorage: firstSession,
      locks: window.navigator.locks,
    })
    const second = new ConfirmationIdentity({
      localStorage,
      sessionStorage: secondSession,
      locks: window.navigator.locks,
    })

    const [firstKey, secondKey] = await Promise.all([
      first.forRequest('request-legacy-race'),
      second.forRequest('request-legacy-race'),
    ])

    expect(firstKey).toBe('legacy-A')
    expect(secondKey).toBe('legacy-A')
    expect(localStorage.getItem(key)).toBe('legacy-A')
    expect(await second.forRequest('request-legacy-race', 'accepted-key')).toBe(
      'legacy-A'
    )
  })

  it('converges independent browser profiles on the accepted key', async () => {
    const first = new ConfirmationIdentity({
      localStorage: memoryStorage(),
      sessionStorage: memoryStorage(),
      locks: webLockManager(),
    })
    const second = new ConfirmationIdentity({
      localStorage: memoryStorage(),
      sessionStorage: memoryStorage(),
      locks: webLockManager(),
    })
    const [localA, localB] = await Promise.all([
      first.forRequest('request-profiles'),
      second.forRequest('request-profiles'),
    ])
    expect(localA).not.toBe(localB)

    const [recoveredA, recoveredB] = await Promise.all([
      first.forRequest('request-profiles', 'accepted-B', 'confirming'),
      second.forRequest('request-profiles', 'accepted-B', 'confirming'),
    ])
    expect(recoveredA).toBe('accepted-B')
    expect(recoveredB).toBe('accepted-B')
    expect(
      await first.forRequest('request-profiles', 'accepted-B', 'confirmed')
    ).toBe('accepted-B')
    expect(
      await second.forRequest('request-profiles', 'accepted-B', 'confirmed')
    ).toBe('accepted-B')
  })

  it('fails closed when an accepted-state request has no accepted key', async () => {
    const identity = new ConfirmationIdentity()
    await identity.forRequest('request-missing-accepted')
    await expect(
      identity.forRequest('request-missing-accepted', null, 'confirming')
    ).rejects.toThrow('confirmation identity unavailable')
  })

  it('keeps the current tab identity after an external rewrite', async () => {
    const identity = new ConfirmationIdentity()
    const allocated = await identity.forRequest('request-stable')
    window.localStorage.setItem(
      'studio-agent-confirmation:request-stable',
      'external-replacement'
    )
    expect(await identity.forRequest('request-stable')).toBe(allocated)
    expect(
      await identity.forRequest(
        'request-stable',
        'accepted-other',
        'confirming'
      )
    ).toBe('accepted-other')
    expect(
      await identity.forRequest('request-stable', 'accepted-other', 'confirmed')
    ).toBe('accepted-other')
  })
})
