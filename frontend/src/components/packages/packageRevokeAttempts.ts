import { newSubmissionKey } from '../../features/sharedResources/sharedResourceSource'
import {
  readStoredValue,
  writeStoredValue,
} from '../../lib/packageShareAttemptStorage'

function storageKey(
  userId: string,
  workspaceId: string,
  packageId: number,
  targetId: string,
  generation: number,
  kind: 'operation' | 'confirmation'
) {
  return [
    'agent-legion.package-revoke.v1',
    userId,
    workspaceId,
    packageId,
    targetId,
    generation,
    kind,
  ].join(':')
}

export function packageRevokeAttempt(
  userId: string,
  workspaceId: string,
  packageId: number,
  targetId: string,
  generation: number,
  renew = false
) {
  const read = (kind: 'operation' | 'confirmation') => {
    const key = storageKey(
      userId,
      workspaceId,
      packageId,
      targetId,
      generation,
      kind
    )
    if (!renew) {
      const existing = readStoredValue(key)
      if (existing) return existing
    }
    const created = newSubmissionKey()
    writeStoredValue(key, created)
    return created
  }
  return {
    idempotencyKey: read('operation'),
    confirmationKey: read('confirmation'),
  }
}
