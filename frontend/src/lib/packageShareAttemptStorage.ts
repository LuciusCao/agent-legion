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

const memoryValues = new Map<
  string,
  { value: string | null; persistentAtFailure: string | null | undefined }
>()

function readPersistent(key: string) {
  try {
    return window.localStorage.getItem(key)
  } catch {
    return undefined
  }
}

export function readStoredValue(key: string) {
  const overlay = memoryValues.get(key)
  try {
    const persistent = window.localStorage.getItem(key)
    if (!overlay) return persistent
    if (
      overlay.persistentAtFailure === undefined ||
      overlay.persistentAtFailure === persistent
    ) {
      return overlay.value
    }
    memoryValues.delete(key)
    return persistent
  } catch {
    return overlay?.value ?? null
  }
}

export function writeStoredValue(key: string, value: string) {
  try {
    window.localStorage.setItem(key, value)
    memoryValues.delete(key)
  } catch {
    memoryValues.set(key, { value, persistentAtFailure: readPersistent(key) })
  }
}

export function removeStoredValue(key: string) {
  try {
    window.localStorage.removeItem(key)
    memoryValues.delete(key)
  } catch {
    memoryValues.set(key, {
      value: null,
      persistentAtFailure: readPersistent(key),
    })
  }
}
