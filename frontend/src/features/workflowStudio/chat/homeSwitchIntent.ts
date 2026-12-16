export type Intent = { id: string; generation: number }

export function newHomeSwitchIntent(generation: number): Intent {
  return { id: window.crypto.randomUUID(), generation }
}

export function isFailedIntentConflict(error: Error): boolean {
  const { status, detail } = error as Error & {
    status?: unknown
    detail?: unknown
  }
  return (
    status === 409 &&
    typeof detail === 'object' &&
    detail !== null &&
    (detail as { code?: unknown }).code === 'home_switch_intent_failed'
  )
}
