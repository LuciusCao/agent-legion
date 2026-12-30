import { useId, type ReactNode } from 'react'
import {
  Box,
  Button,
  Dialog,
  DialogActions,
  DialogContent,
  DialogTitle,
  IconButton,
  type DialogProps,
} from '@mui/material'
import { MaterialIcon, type MaterialIconName } from '../MaterialIcon'
import {
  useRunDetailsDialogFocus,
  type RestoreFocusRef,
} from './useRunDetailsDialogFocus'

export function RunActionIcon({ name }: { name: MaterialIconName }) {
  return (
    <MaterialIcon
      name={name}
      aria-hidden
      focusable="false"
      sx={{ fontSize: 14, width: 14, height: 14 }}
    />
  )
}

type RunDetailsDialogProps = {
  open: boolean
  onClose: () => void
  title: string
  children: ReactNode
  contentClassName?: string
  titleActions?: ReactNode
  maxWidth?: DialogProps['maxWidth']
  restoreFocusRef?: RestoreFocusRef
}

export function RunDetailsDialog({
  open,
  onClose,
  title,
  children,
  contentClassName,
  titleActions,
  maxWidth = 'sm',
  restoreFocusRef,
}: RunDetailsDialogProps) {
  const titleId = useId()
  const scheduleRestoreFocus = useRunDetailsDialogFocus(open, restoreFocusRef)
  return (
    <Dialog
      open={open}
      onClose={onClose}
      aria-labelledby={titleId}
      fullWidth
      maxWidth={maxWidth}
      TransitionProps={{ onExited: scheduleRestoreFocus }}
    >
      <DialogTitle
        id={`${titleId}-heading`}
        sx={{
          display: 'flex',
          alignItems: 'center',
          justifyContent: 'space-between',
          gap: 2,
        }}
      >
        <Box
          id={titleId}
          component="span"
          sx={{ minWidth: 0, overflowWrap: 'anywhere' }}
        >
          {title}
        </Box>
        <Box sx={{ display: 'flex', alignItems: 'center', flexShrink: 0 }}>
          {titleActions}
          <IconButton
            aria-label={`关闭${title}`}
            onClick={onClose}
            size="small"
            autoFocus
          >
            <MaterialIcon name="close" />
          </IconButton>
        </Box>
      </DialogTitle>
      <DialogContent className={contentClassName}>{children}</DialogContent>
      <DialogActions>
        <Button onClick={onClose}>关闭</Button>
      </DialogActions>
    </Dialog>
  )
}
