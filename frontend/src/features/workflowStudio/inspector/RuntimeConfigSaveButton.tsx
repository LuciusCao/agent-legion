import { useState } from 'react'
import { Button } from '@mui/material'
import { RuntimeConfigConfirmation } from '../shared/RuntimeConfigConfirmation'

export function RuntimeConfigSaveButton({
  disabled,
  saving,
  className,
  onSave,
}: {
  disabled: boolean
  saving: boolean
  className?: string
  onSave: () => Promise<unknown>
}) {
  const [confirmOpen, setConfirmOpen] = useState(false)
  return (
    <>
      <Button
        className={className}
        variant="contained"
        size="small"
        disabled={disabled}
        onClick={() => setConfirmOpen(true)}
        sx={{ borderRadius: '8px', ml: 'auto', whiteSpace: 'nowrap' }}
      >
        {saving ? '保存中…' : '保存运行配置'}
      </Button>
      <RuntimeConfigConfirmation
        open={confirmOpen}
        busy={saving}
        onClose={() => setConfirmOpen(false)}
        onConfirm={async () => {
          await onSave()
          setConfirmOpen(false)
        }}
      />
    </>
  )
}
