export class ConfirmationIdentityUnavailableError extends Error {
  constructor() {
    super('confirmation identity unavailable')
  }
}

type ConfirmationKeyOptions = {
  localStorage?: Storage
  sessionStorage?: Storage
  locks?: LockManager
}

function browserStorage(kind: 'localStorage' | 'sessionStorage'): Storage {
  try {
    return window[kind]
  } catch {
    throw new ConfirmationIdentityUnavailableError()
  }
}

export async function confirmationKeyFor(
  requestId: string,
  acceptedKey?: string | null,
  options: ConfirmationKeyOptions = {}
): Promise<string> {
  if (acceptedKey) return acceptedKey
  const key = `studio-agent-confirmation:${requestId}`
  const local = options.localStorage ?? browserStorage('localStorage')
  const session = options.sessionStorage ?? browserStorage('sessionStorage')
  const locks = options.locks ?? window.navigator.locks
  if (!locks) throw new ConfirmationIdentityUnavailableError()
  try {
    return await locks.request(key, async () => {
      let existing: string | null
      try {
        existing = local.getItem(key)
      } catch {
        throw new ConfirmationIdentityUnavailableError()
      }
      if (existing) return existing
      let legacy: string | null
      try {
        legacy = session.getItem(key)
      } catch {
        legacy = null
      }
      const value = legacy ?? window.crypto.randomUUID()
      try {
        local.setItem(key, value)
      } catch {
        throw new ConfirmationIdentityUnavailableError()
      }
      return value
    })
  } catch (error) {
    if (error instanceof ConfirmationIdentityUnavailableError) throw error
    throw new ConfirmationIdentityUnavailableError()
  }
}

export class ConfirmationIdentity {
  private value: { requestId: string; key: string } | null = null

  constructor(private options: ConfirmationKeyOptions = {}) {}

  async forRequest(
    requestId: string,
    acceptedKey?: string | null,
    status:
      | 'pending'
      | 'confirming'
      | 'confirmed'
      | 'cancelled'
      | 'expired' = 'pending'
  ): Promise<string> {
    if (acceptedKey && (status === 'confirming' || status === 'confirmed')) {
      this.value = { requestId, key: acceptedKey }
      return acceptedKey
    }
    if (status === 'confirming' || status === 'confirmed') {
      throw new ConfirmationIdentityUnavailableError()
    }
    if (this.value?.requestId === requestId) return this.value.key
    const key = await confirmationKeyFor(requestId, acceptedKey, this.options)
    this.value = { requestId, key }
    return key
  }
}
