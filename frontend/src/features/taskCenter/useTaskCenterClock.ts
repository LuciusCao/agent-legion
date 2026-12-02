import { useEffect, useState } from 'react'

const CLOCK_TICK_MS = 10_000

export function useTaskCenterClock(): number {
  const [nowMs, setNowMs] = useState(() => Date.now())
  useEffect(() => {
    const timer = window.setInterval(() => setNowMs(Date.now()), CLOCK_TICK_MS)
    return () => window.clearInterval(timer)
  }, [])
  return nowMs
}
