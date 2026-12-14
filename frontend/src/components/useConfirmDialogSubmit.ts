import { useRef, useState } from 'react'

export function useConfirmDialogSubmit({
  busy,
  confirmDisabled,
  onClose,
  onConfirm,
}: {
  busy: boolean
  confirmDisabled: boolean
  onClose: () => void
  onConfirm: () => void | Promise<void>
}) {
  const [isSubmitting, setIsSubmitting] = useState(false)
  const inFlight = useRef(false)
  const resolving = busy || isSubmitting

  const handleClose = () => {
    if (!resolving) onClose()
  }

  const handleConfirm = async () => {
    if (inFlight.current || busy || confirmDisabled) return
    inFlight.current = true
    let asynchronous = false
    try {
      const pending = onConfirm()
      if (pending) {
        asynchronous = true
        setIsSubmitting(true)
        await pending
      }
    } catch (err) {
      // Callers present their own errors; retain a console fallback for rejections.
      console.error('ConfirmDialog onConfirm failed:', err)
    } finally {
      inFlight.current = false
      if (asynchronous) setIsSubmitting(false)
    }
  }

  return { resolving, handleClose, handleConfirm }
}
