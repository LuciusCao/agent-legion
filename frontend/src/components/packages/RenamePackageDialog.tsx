import { useRef, useState } from 'react'
import {
  Alert,
  Button,
  Dialog,
  DialogActions,
  DialogContent,
  DialogTitle,
  TextField,
  useMediaQuery,
} from '@mui/material'
import type { ReleasePackage } from '../../api/releasePackages'
import { toErrorMessage } from '../../lib/queryError'
import {
  normalizePackageName,
  packageNameError,
  PACKAGE_NAME_MAX_CODE_POINTS,
} from './packageName'
import styles from './PackageIdentity.module.css'

export function RenamePackageDialog({
  package: pkg,
  onRename,
  onClose,
}: {
  package: ReleasePackage
  onRename: (pkg: ReleasePackage, name: string) => Promise<void>
  onClose: () => void
}) {
  const compact = useMediaQuery('(max-width:600px)')
  const [name, setName] = useState(pkg.name)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<unknown>(null)
  const busyRef = useRef(false)
  const validationError = packageNameError(name)

  const submit = async () => {
    if (busyRef.current || validationError) return
    busyRef.current = true
    setBusy(true)
    setError(null)
    try {
      await onRename(pkg, normalizePackageName(name))
      onClose()
    } catch (renameError) {
      setError(renameError)
    } finally {
      busyRef.current = false
      setBusy(false)
    }
  }

  return (
    <Dialog
      open
      onClose={() => {
        if (!busy) onClose()
      }}
      fullWidth
      maxWidth="sm"
      fullScreen={compact}
      disableEscapeKeyDown={busy}
      aria-labelledby="rename-package-title"
    >
      <DialogTitle id="rename-package-title" tabIndex={-1}>
        重命名发布包 #{pkg.id}
      </DialogTitle>
      <DialogContent>
        <p>
          编号 <code>#{pkg.id}</code>{' '}
          保持不变。名称可重复，清除显示名后按未命名包展示。
        </p>
        <TextField
          label="显示名"
          value={name}
          onChange={(event) => setName(event.target.value)}
          error={Boolean(validationError)}
          helperText={
            validationError ?? '最多 120 个 Unicode 字符；不能包含控制字符。'
          }
          fullWidth
          margin="normal"
          autoFocus
          disabled={busy}
          inputProps={{ 'aria-label': `发布包 #${pkg.id} 显示名` }}
          onKeyDown={(event) => {
            if (event.key === 'Enter') {
              event.preventDefault()
              void submit()
            }
          }}
        />
        <div className={styles.nameCount}>
          {Array.from(name).length} / {PACKAGE_NAME_MAX_CODE_POINTS}
        </div>
        {error !== null && (
          <Alert severity="error" role="alert">
            重命名失败：{toErrorMessage(error)}。当前显示名保持为「
            {pkg.name || '未命名'}」。
          </Alert>
        )}
        {busy && <p role="status">正在保存并刷新列表与详情；请勿重复提交…</p>}
      </DialogContent>
      <DialogActions>
        <Button onClick={() => setName('')} disabled={busy || name === ''}>
          清除显示名
        </Button>
        <Button onClick={onClose} disabled={busy}>
          取消
        </Button>
        <Button
          variant="contained"
          onClick={() => void submit()}
          disabled={busy || Boolean(validationError)}
        >
          {busy ? '正在保存…' : '保存名称'}
        </Button>
      </DialogActions>
    </Dialog>
  )
}
