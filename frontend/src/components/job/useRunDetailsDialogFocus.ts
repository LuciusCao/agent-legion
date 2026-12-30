import { useCallback, useEffect, useRef } from 'react'

export type RestoreFocusRef = { readonly current: HTMLElement | null }

export function useRunDetailsDialogFocus(
  open: boolean,
  restoreFocusRef?: RestoreFocusRef
) {
  const openRef = useRef(open)
  useEffect(() => {
    openRef.current = open
  }, [open])
  const scheduleRestoreFocus = useCallback(() => {
    if (!restoreFocusRef) return
    requestAnimationFrame(() => {
      if (!openRef.current) restoreFocusRef.current?.focus()
    })
  }, [restoreFocusRef])
  useEffect(() => {
    return () => {
      if (!openRef.current) return
      openRef.current = false
      scheduleRestoreFocus()
    }
  }, [scheduleRestoreFocus])
  return scheduleRestoreFocus
}
