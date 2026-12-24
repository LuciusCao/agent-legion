import { useEffect, useRef, useState } from 'react'
import { Button } from '@mui/material'
import { Check, ContentCopy, ErrorOutline } from '@mui/icons-material'
import styles from './PackageIdentity.module.css'

async function writeClipboard(value: string) {
  if (navigator.clipboard?.writeText) {
    try {
      await navigator.clipboard.writeText(value)
      return true
    } catch {
      // Continue with the selection-based copy path.
    }
  }
  const previousFocus = document.activeElement
  const textarea = document.createElement('textarea')
  textarea.value = value
  textarea.readOnly = true
  textarea.style.position = 'fixed'
  textarea.style.opacity = '0'
  document.body.appendChild(textarea)
  textarea.select()
  const copied = document.execCommand('copy')
  textarea.remove()
  if (previousFocus instanceof HTMLElement) previousFocus.focus()
  return copied
}

export function PackageIdCopyButton({ packageId }: { packageId: number }) {
  const value = `#${packageId}`
  const [state, setState] = useState<'idle' | 'copied' | 'error'>('idle')
  const timerRef = useRef<number | null>(null)
  const attemptRef = useRef(0)

  useEffect(
    () => () => {
      if (timerRef.current !== null) window.clearTimeout(timerRef.current)
    },
    []
  )

  const copy = async () => {
    const attempt = ++attemptRef.current
    if (timerRef.current !== null) window.clearTimeout(timerRef.current)
    try {
      if (!(await writeClipboard(value))) throw new Error('copy failed')
      if (attempt !== attemptRef.current) return
      setState('copied')
      timerRef.current = window.setTimeout(() => {
        if (attempt === attemptRef.current) setState('idle')
      }, 2200)
    } catch {
      if (attempt === attemptRef.current) setState('error')
    }
  }

  return (
    <span className={styles.copyControl}>
      <Button
        type="button"
        size="small"
        variant="text"
        className={styles.copyButton}
        aria-label={`复制发布包编号 ${value}`}
        title={
          state === 'error' ? `复制失败，请手动选择 ${value}` : `复制 ${value}`
        }
        onClick={() => void copy()}
      >
        <code>{value}</code>
        {state === 'copied' ? (
          <Check fontSize="small" aria-hidden="true" />
        ) : state === 'error' ? (
          <ErrorOutline fontSize="small" aria-hidden="true" />
        ) : (
          <ContentCopy fontSize="small" aria-hidden="true" />
        )}
      </Button>
      <span className={styles.srOnly} role="status" aria-live="polite">
        {state === 'copied'
          ? `已复制 ${value}`
          : state === 'error'
            ? `复制失败，请手动选择 ${value}`
            : ''}
      </span>
      {state === 'error' && (
        <input
          className={styles.manualCopy}
          aria-label={`手动复制发布包编号 ${value}`}
          value={value}
          readOnly
          autoFocus
          onFocus={(event) => event.currentTarget.select()}
          onClick={(event) => event.currentTarget.select()}
        />
      )}
    </span>
  )
}
