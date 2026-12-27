import { useEffect, useLayoutEffect, useRef, useState } from 'react'
import { useMediaQuery } from '@mui/material'

export function useJobRerunDialogSafety(open: boolean) {
  const [forceRecompute, setForceRecompute] = useState(false)
  const returnFocusRef = useRef<HTMLElement | null>(null)
  const wasOpenRef = useRef(false)
  const restoreFocusOnCloseRef = useRef(false)
  const fullScreen = useMediaQuery('(max-width:600px)')

  useLayoutEffect(() => {
    if (open && !wasOpenRef.current) {
      returnFocusRef.current = document.activeElement as HTMLElement | null
    }
    wasOpenRef.current = open
  }, [open])

  useEffect(() => {
    if (!open) return
    // eslint-disable-next-line react-hooks/set-state-in-effect
    setForceRecompute(false)
  }, [open])

  useEffect(() => {
    if (!open && restoreFocusOnCloseRef.current) {
      returnFocusRef.current?.focus()
    }
    restoreFocusOnCloseRef.current = open
  }, [open])

  return { forceRecompute, setForceRecompute, fullScreen }
}
