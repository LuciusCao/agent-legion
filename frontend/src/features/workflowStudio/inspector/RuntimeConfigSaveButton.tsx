import { Button } from '@mui/material'
import { RuntimeConfigConfirmation } from '../shared/RuntimeConfigConfirmation'
import { useFrozenActionConfirmation } from '../shared/useFrozenActionConfirmation'

export function RuntimeConfigSaveButton({
  disabled,
  saving,
  className,
  onSave,
  identity,
}: {
  disabled: boolean
  saving: boolean
  className?: string
  onSave: () => Promise<unknown>
  identity: string
}) {
  const confirmation = useFrozenActionConfirmation<() => Promise<unknown>>(
    identity,
    saving
  )
  return (
    <>
      <Button
        className={className}
        variant="contained"
        size="small"
        disabled={disabled}
        onClick={() => confirmation.openConfirmation(onSave)}
        sx={{ borderRadius: '8px', ml: 'auto', whiteSpace: 'nowrap' }}
      >
        {saving ? '保存中…' : '保存运行配置'}
      </Button>
      <RuntimeConfigConfirmation
        open={confirmation.open}
        busy={saving}
        stale={confirmation.stale}
        onClose={confirmation.closeConfirmation}
        onConfirm={async () => {
          await confirmation.confirm((save) => save())
        }}
      />
    </>
  )
}
