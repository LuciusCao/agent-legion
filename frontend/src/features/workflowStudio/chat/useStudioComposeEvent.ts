import { useEffect, useRef, type Dispatch, type SetStateAction } from 'react'
import { STUDIO_COMPOSE_EVENT } from './studioComposeEvents'

export function useStudioComposeEvent(
  disabled: boolean,
  setText: Dispatch<SetStateAction<string>>
) {
  const textareaRef = useRef<HTMLTextAreaElement>(null)
  useEffect(() => {
    function fill(event: Event) {
      if (disabled) return
      const value = (event as CustomEvent<unknown>).detail
      if (typeof value !== 'string') return
      setText(value)
      textareaRef.current?.focus()
    }
    window.addEventListener(STUDIO_COMPOSE_EVENT, fill)
    return () => window.removeEventListener(STUDIO_COMPOSE_EVENT, fill)
  }, [disabled, setText])
  return textareaRef
}
