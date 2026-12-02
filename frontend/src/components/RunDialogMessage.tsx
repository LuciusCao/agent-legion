import {
  Alert,
  Button,
  Dialog,
  DialogActions,
  DialogContent,
  DialogTitle,
} from '@mui/material'

export function RunDialogMessage({
  title,
  message,
  error,
  onClose,
}: {
  title: string
  message: string
  error?: boolean
  onClose: () => void
}) {
  return (
    <Dialog open onClose={onClose} maxWidth="sm" fullWidth>
      <DialogTitle>{title}</DialogTitle>
      <DialogContent>
        {error ? <Alert severity="error">{message}</Alert> : <p>{message}</p>}
      </DialogContent>
      {error && (
        <DialogActions>
          <Button onClick={onClose}>关闭</Button>
        </DialogActions>
      )}
    </Dialog>
  )
}
