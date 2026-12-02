import { newSubmissionKey } from '../features/sharedResources/sharedResourceSource'
import {
  packageShareStorageKey,
  readStoredValue,
  removeStoredValue,
  writeStoredValue,
} from './packageShareAttemptStorage'

function pendingRenewalStorageKey(key: string) {
  return `${key}:renewal-pending`
}

export function hasPendingRenewal(key: string) {
  return readStoredValue(pendingRenewalStorageKey(key)) === '1'
}

function markPendingRenewal(key: string) {
  writeStoredValue(pendingRenewalStorageKey(key), '1')
}

export function packageShareAttemptKey(
  userId: string,
  sourceWorkspaceId: string,
  packageId: number,
  targetWorkspaceId: string
): string {
  const key = packageShareStorageKey(
    userId,
    sourceWorkspaceId,
    packageId,
    targetWorkspaceId
  )
  const existing = readStoredValue(key)
  if (existing) return existing
  const created = newSubmissionKey()
  writeStoredValue(key, created)
  return created
}

export function renewPackageShareAttemptKey(
  userId: string,
  sourceWorkspaceId: string,
  packageId: number,
  targetWorkspaceId: string
): string {
  const key = packageShareStorageKey(
    userId,
    sourceWorkspaceId,
    packageId,
    targetWorkspaceId
  )
  if (hasPendingRenewal(key)) {
    return packageShareAttemptKey(
      userId,
      sourceWorkspaceId,
      packageId,
      targetWorkspaceId
    )
  }
  markPendingRenewal(key)
  const created = newSubmissionKey()
  writeStoredValue(key, created)
  return created
}

export function completePackageShareRenewal(
  userId: string,
  sourceWorkspaceId: string,
  packageId: number,
  targetWorkspaceId: string
) {
  const key = packageShareStorageKey(
    userId,
    sourceWorkspaceId,
    packageId,
    targetWorkspaceId
  )
  removeStoredValue(pendingRenewalStorageKey(key))
}
