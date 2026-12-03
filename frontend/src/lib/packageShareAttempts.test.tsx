import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import {
  completePackageShareRenewal,
  packageShareAttemptKey,
  renewPackageShareAttemptKey,
} from './packageShareAttempts'
import {
  packageShareStorageKey,
  readStoredValue,
} from './packageShareAttemptStorage'

const store = new Map<string, string>()
Object.defineProperty(window, 'localStorage', {
  configurable: true,
  value: {
    get length() {
      return store.size
    },
    clear: () => store.clear(),
    getItem: (key: string) => store.get(key) ?? null,
    key: (index: number) => [...store.keys()][index] ?? null,
    removeItem: (key: string) => void store.delete(key),
    setItem: (key: string, value: string) => void store.set(key, String(value)),
  } satisfies Storage,
})

beforeEach(() => {
  window.localStorage.clear()
})

afterEach(() => {
  vi.restoreAllMocks()
})

describe('packageShareAttemptStorage failure overlays', () => {
  it('keeps failed renewal writes and removals consistent until storage recovers', () => {
    const ids = ['u-storage', 'ws1', 31, 'ws2'] as const
    const key = packageShareStorageKey(...ids)
    const pendingKey = `${key}:renewal-pending`
    const original = packageShareAttemptKey(...ids)
    const setItem = vi
      .spyOn(window.localStorage, 'setItem')
      .mockImplementation(() => {
        throw new Error('write denied')
      })

    const renewed = renewPackageShareAttemptKey(...ids)
    expect(renewed).not.toBe(original)
    expect(packageShareAttemptKey(...ids)).toBe(renewed)
    expect(readStoredValue(pendingKey)).toBe('1')
    setItem.mockRestore()

    const removeItem = vi
      .spyOn(window.localStorage, 'removeItem')
      .mockImplementation(() => {
        throw new Error('remove denied')
      })
    completePackageShareRenewal(...ids)
    expect(readStoredValue(pendingKey)).toBeNull()
    removeItem.mockRestore()

    completePackageShareRenewal(...ids)
    const next = renewPackageShareAttemptKey(...ids)
    expect(next).not.toBe(renewed)
    expect(packageShareAttemptKey(...ids)).toBe(next)
    completePackageShareRenewal(...ids)
  })

  it('drops a stale write overlay when another tab changes persistent storage', () => {
    const ids = ['u-storage', 'ws1', 32, 'ws2'] as const
    const key = packageShareStorageKey(...ids)
    const original = packageShareAttemptKey(...ids)
    const setItem = vi
      .spyOn(window.localStorage, 'setItem')
      .mockImplementation(() => {
        throw new Error('write denied')
      })
    const renewed = renewPackageShareAttemptKey(...ids)
    expect(packageShareAttemptKey(...ids)).toBe(renewed)
    setItem.mockRestore()

    window.localStorage.removeItem(key)
    expect(readStoredValue(key)).toBeNull()
    const recreated = packageShareAttemptKey(...ids)
    expect(recreated).not.toBe(original)
    expect(recreated).not.toBe(renewed)
    expect(readStoredValue(key)).toBe(recreated)
    completePackageShareRenewal(...ids)
  })
})
