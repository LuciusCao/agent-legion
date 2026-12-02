export function packageShareStorageKey(
  userId: string,
  sourceWorkspaceId: string,
  packageId: number,
  targetWorkspaceId: string
) {
  return [
    'agent-legion.package-share.v1',
    userId,
    sourceWorkspaceId,
    String(packageId),
    targetWorkspaceId,
  ].join(':')
}

const memoryValues = new Map<string, string>()

export function readStoredValue(key: string) {
  try {
    return window.localStorage.getItem(key) ?? memoryValues.get(key) ?? null
  } catch {
    return memoryValues.get(key) ?? null
  }
}

export function writeStoredValue(key: string, value: string) {
  memoryValues.set(key, value)
  try {
    window.localStorage.setItem(key, value)
  } catch {
    // The in-memory value still protects retries when storage is unavailable.
  }
}

export function removeStoredValue(key: string) {
  memoryValues.delete(key)
  try {
    window.localStorage.removeItem(key)
  } catch {
    // The in-memory value is cleared even when persistent storage is unavailable.
  }
}
