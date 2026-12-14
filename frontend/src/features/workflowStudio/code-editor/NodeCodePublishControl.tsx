import { useState } from 'react'
import { Button } from '@mui/material'
import { NodeCodeConfirmationDialog } from './NodeCodeConfirmationDialog'

export function NodeCodePublishControl({
  nodeKey,
  codePreview,
  busy,
  disabled,
  disabledReason,
  onPublish,
}: {
  nodeKey: string
  codePreview?: string | null
  busy: boolean
  disabled?: boolean
  disabledReason?: string
  onPublish: () => Promise<void>
}) {
  const [open, setOpen] = useState(false)
  return (
    <>
      <span title={disabled ? disabledReason : undefined}>
        <Button
          variant="outlined"
          size="small"
          onClick={() => setOpen(true)}
          disabled={busy || disabled}
        >
          发布
        </Button>
      </span>
      <NodeCodeConfirmationDialog
        action="publish"
        nodeKey={nodeKey}
        open={open}
        busy={busy}
        codePreview={codePreview}
        onClose={() => setOpen(false)}
        onConfirm={async () => {
          await onPublish()
          setOpen(false)
        }}
      />
    </>
  )
}
