import { newSubmissionKey } from '../features/sharedResources/sharedResourceSource'

const memoryKeys = new Map<string, string>()

function storageKey(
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

function readKey(key: string) {
  try {
    return window.localStorage.getItem(key) ?? memoryKeys.get(key) ?? null
  } catch {
    return memoryKeys.get(key) ?? null
  }
}

function writeKey(key: string, value: string) {
  memoryKeys.set(key, value)
  try {
    window.localStorage.setItem(key, value)
  } catch {
    // The in-memory key still protects retries when storage is unavailable.
  }
}

export function packageShareAttemptKey(
  userId: string,
  sourceWorkspaceId: string,
  packageId: number,
  targetWorkspaceId: string
): string {
  const key = storageKey(
    userId,
    sourceWorkspaceId,
    packageId,
    targetWorkspaceId
  )
  const existing = readKey(key)
  if (existing) return existing
  const created = newSubmissionKey()
  writeKey(key, created)
  return created
}

export function renewPackageShareAttemptKey(
  userId: string,
  sourceWorkspaceId: string,
  packageId: number,
  targetWorkspaceId: string
): string {
  const key = storageKey(
    userId,
    sourceWorkspaceId,
    packageId,
    targetWorkspaceId
  )
  const created = newSubmissionKey()
  writeKey(key, created)
  return created
}
