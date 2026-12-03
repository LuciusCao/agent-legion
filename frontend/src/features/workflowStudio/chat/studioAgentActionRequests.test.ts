// @vitest-environment jsdom

import { beforeEach, describe, expect, it } from 'vitest'
import {
  actionRequestFromToolCall,
  actionStatusLabel,
  confirmationKeyFor,
  requestPreview,
} from './studioAgentActionRequests'
import {
  makeRunCreateRequest,
  makeRunResumeRequest,
  makeStudioActionRequest,
} from '../../../testing/studioAgentWorkspaceFixtures'
import type { ToolCallView } from './studioChatMessages'

function call(output: unknown): ToolCallView {
  return {
    toolCallId: 'call-1',
    title: 'request_run_create',
    status: 'completed',
    rawInput: null,
    outputText: typeof output === 'string' ? output : JSON.stringify(output),
  }
}

function installLocalStorageStub() {
  const store = new Map<string, string>()
  const stub: Storage = {
    get length() {
      return store.size
    },
    clear: () => store.clear(),
    getItem: (key) => store.get(key) ?? null,
    key: (index) => [...store.keys()][index] ?? null,
    removeItem: (key) => void store.delete(key),
    setItem: (key, value) => void store.set(key, String(value)),
  }
  Object.defineProperty(window, 'localStorage', {
    configurable: true,
    value: stub,
  })
}

describe('studio agent action request model', () => {
  beforeEach(() => {
    installLocalStorageStub()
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
    expect(actionStatusLabel(request)).toBe('awaiting_confirmation')
    expect(makeStudioActionRequest().result).toBeNull()
  })

  it('reuses one confirmation idempotency key across reload-style reads', () => {
    const first = confirmationKeyFor('request-1')
    expect(confirmationKeyFor('request-1')).toBe(first)
    expect(confirmationKeyFor('request-2')).not.toBe(first)
  })

  it('restores and migrates confirmation identity after the original tab closes', () => {
    const first = confirmationKeyFor('request-persistent')
    window.sessionStorage.clear()
    expect(confirmationKeyFor('request-persistent')).toBe(first)

    window.sessionStorage.setItem(
      'studio-agent-confirmation:request-legacy',
      'legacy-confirmation-key'
    )
    expect(confirmationKeyFor('request-legacy')).toBe('legacy-confirmation-key')
    window.sessionStorage.clear()
    expect(confirmationKeyFor('request-legacy')).toBe('legacy-confirmation-key')
  })
})
