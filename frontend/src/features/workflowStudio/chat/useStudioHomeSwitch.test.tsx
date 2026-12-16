import { useRef } from 'react'
import { act, renderHook } from '@testing-library/react'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { makeStudioChatSession } from '../../../testing/studioChatSessionFixtures'
import { useStudioHomeSwitch } from './useStudioHomeSwitch'
import { useStudioSessionSnapshot } from './useStudioSessionSnapshot'

const api = vi.hoisted(() => ({ switch: vi.fn() }))
vi.mock('../../../api/studioAgentHomeSwitch', () => ({
  switchStudioChatHome: api.switch,
}))

describe('useStudioHomeSwitch', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    let sequence = 0
    Object.defineProperty(window.crypto, 'randomUUID', {
      configurable: true,
      value: () => `intent-${++sequence}`,
    })
  })

  it('coalesces double submission and reuses an uncertain intent on retry', async () => {
    const session = makeStudioChatSession()
    let resolveSwitch!: (value: { session: typeof session }) => void
    api.switch.mockReturnValueOnce(
      new Promise((resolve) => {
        resolveSwitch = resolve
      })
    )
    const onApplied = vi.fn().mockReturnValue(true)
    const { result } = renderHook(() =>
      useStudioHomeSwitch({
        workspaceId: 'home',
        session,
        onApplied,
        refresh: vi.fn(),
      })
    )

    act(() => {
      void result.current.switchHome('target')
      void result.current.switchHome('target')
    })
    expect(api.switch).toHaveBeenCalledTimes(1)
    expect(result.current.switchingWorkspaceId).toBe('target')
    await act(async () => {
      resolveSwitch({
        session: makeStudioChatSession({
          home_workspace_id: 'target',
          home_generation: 2,
        }),
      })
      await Promise.resolve()
    })
    expect(onApplied).toHaveBeenCalledTimes(1)
    expect(result.current.switchingWorkspaceId).toBeNull()

    api.switch.mockRejectedValueOnce(new Error('network lost'))
    await act(async () => result.current.switchHome('target'))
    expect(result.current.switchError?.message).toBe('network lost')
    api.switch.mockResolvedValueOnce({
      session: makeStudioChatSession({
        home_workspace_id: 'target',
        home_generation: 2,
      }),
    })
    await act(async () => result.current.switchHome('target'))
    expect(api.switch.mock.calls[2][2]).toEqual(api.switch.mock.calls[1][2])
  })

  it('starts a fresh intent after a generation conflict and recovers', async () => {
    const refresh = vi.fn()
    const session = makeStudioChatSession()
    api.switch
      .mockRejectedValueOnce(Object.assign(new Error('stale'), { status: 409 }))
      .mockResolvedValueOnce({
        session: makeStudioChatSession({
          home_workspace_id: 'target',
          home_generation: 2,
        }),
      })
    const { result } = renderHook(() =>
      useStudioHomeSwitch({
        workspaceId: 'home',
        session,
        onApplied: vi.fn().mockReturnValue(true),
        refresh,
      })
    )
    await act(async () => result.current.switchHome('target'))
    expect(api.switch).toHaveBeenCalledTimes(1)
    expect(refresh).toHaveBeenCalledTimes(1)
    await act(async () => result.current.switchHome('target'))
    expect(api.switch).toHaveBeenCalledTimes(2)
    expect(api.switch.mock.calls[0][2].intent_id).not.toBe(
      api.switch.mock.calls[1][2].intent_id
    )
    expect(result.current.switchError).toBeNull()
  })

  it('replaces a confirmed failed intent once in the same click', async () => {
    const refresh = vi.fn()
    const session = makeStudioChatSession()
    api.switch
      .mockRejectedValueOnce(
        Object.assign(new Error('failed startup'), {
          status: 409,
          detail: {
            code: 'home_switch_intent_failed',
            message: 'Home switch intent failed; retry with a new intent',
          },
        })
      )
      .mockResolvedValueOnce({
        session: makeStudioChatSession({
          home_workspace_id: 'target',
          home_generation: 2,
        }),
      })
    const onApplied = vi.fn().mockReturnValue(true)
    const { result } = renderHook(() =>
      useStudioHomeSwitch({
        workspaceId: 'home',
        session,
        onApplied,
        refresh,
      })
    )

    await act(async () => result.current.switchHome('target'))

    expect(api.switch).toHaveBeenCalledTimes(2)
    const first = api.switch.mock.calls[0][2]
    const second = api.switch.mock.calls[1][2]
    expect(first.intent_id).toBe('intent-1')
    expect(second.intent_id).toBe('intent-2')
    expect(second.expected_generation).toBe(first.expected_generation)
    expect(onApplied).toHaveBeenCalledTimes(1)
    expect(onApplied.mock.calls[0][0].home_workspace_id).toBe('target')
    expect(result.current.switchError).toBeNull()
    expect(refresh).not.toHaveBeenCalled()
  })

  it('reuses the replacement id when its network outcome is uncertain', async () => {
    const session = makeStudioChatSession()
    api.switch
      .mockRejectedValueOnce(
        Object.assign(new Error('failed startup'), {
          status: 409,
          detail: { code: 'home_switch_intent_failed' },
        })
      )
      .mockRejectedValueOnce(new Error('network lost'))
      .mockResolvedValueOnce({
        session: makeStudioChatSession({
          home_workspace_id: 'target',
          home_generation: 2,
        }),
      })
    const { result } = renderHook(() =>
      useStudioHomeSwitch({
        workspaceId: 'home',
        session,
        onApplied: vi.fn().mockReturnValue(true),
        refresh: vi.fn(),
      })
    )

    await act(async () => result.current.switchHome('target'))
    expect(result.current.switchError?.message).toBe('network lost')
    await act(async () => result.current.switchHome('target'))

    const replacement = api.switch.mock.calls[1][2]
    expect(replacement.intent_id).toBe('intent-2')
    expect(api.switch.mock.calls[2][2]).toEqual(replacement)
  })

  it('refuses a running session before any API call', async () => {
    const { result } = renderHook(() =>
      useStudioHomeSwitch({
        workspaceId: 'home',
        session: makeStudioChatSession({ status: 'running' }),
        onApplied: vi.fn(),
        refresh: vi.fn(),
      })
    )
    await act(async () => result.current.switchHome('target'))
    expect(api.switch).not.toHaveBeenCalled()
  })
})

describe('useStudioSessionSnapshot', () => {
  it('rejects lower Home generations even after switching back', () => {
    const { result } = renderHook(() =>
      useStudioSessionSnapshot(useRef('session-1'))
    )
    const homeA1 = makeStudioChatSession()
    const homeB2 = makeStudioChatSession({
      home_workspace_id: 'target',
      home_generation: 2,
    })
    const homeA3 = makeStudioChatSession({ home_generation: 3 })
    act(() => result.current.setSession(homeA1))
    act(() => result.current.setSession(homeB2))
    act(() => result.current.setSession(homeA1))
    expect(result.current.session).toEqual(homeB2)
    act(() => result.current.setSession(homeA3))
    act(() => result.current.setSession(homeB2))
    expect(result.current.session).toEqual(homeA3)
  })
})
