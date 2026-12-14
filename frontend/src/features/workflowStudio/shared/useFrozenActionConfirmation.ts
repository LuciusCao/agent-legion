import { useEffect, useLayoutEffect, useRef, useState } from 'react'

type FrozenConfirmation<T> = { identity: string; value: T }

export function useFrozenActionConfirmation<T>(
  identity: string,
  blocked = false
) {
  const [pending, setPending] = useState<FrozenConfirmation<T> | null>(null)
  const mounted = useRef(true)
  const latestIdentity = useRef(identity)
  const latestBlocked = useRef(blocked)
  const latestPending = useRef<FrozenConfirmation<T> | null>(null)

  useLayoutEffect(() => {
    latestIdentity.current = identity
    latestBlocked.current = blocked
    latestPending.current = pending
  }, [identity, blocked, pending])
  useEffect(() => {
    mounted.current = true
    return () => {
      mounted.current = false
    }
  }, [])

  function isCurrent() {
    const current = latestPending.current
    return Boolean(
      mounted.current && current && current.identity === latestIdentity.current
    )
  }

  function openConfirmation(value: T) {
    if (!mounted.current || latestBlocked.current || latestPending.current)
      return
    const next = { identity, value }
    latestPending.current = next
    setPending(next)
  }

  function closeConfirmation() {
    latestPending.current = null
    setPending(null)
  }

  async function confirm<R>(
    execute: (value: T) => R | Promise<R>,
    settle?: (result: R, value: T) => void | Promise<void>
  ): Promise<boolean> {
    const current = latestPending.current
    if (!current || latestBlocked.current || !isCurrent()) return false
    const result = await execute(current.value)
    if (!isCurrent()) return false
    if (settle) await settle(result, current.value)
    if (!isCurrent()) return false
    closeConfirmation()
    return true
  }

  return {
    open: pending !== null,
    stale: pending !== null && pending.identity !== identity,
    isCurrent,
    openConfirmation,
    closeConfirmation,
    confirm,
  }
}
