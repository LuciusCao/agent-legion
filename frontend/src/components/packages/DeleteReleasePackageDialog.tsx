import { useLayoutEffect, useRef } from 'react'
import {
  Alert,
  Button,
  CircularProgress,
  Dialog,
  DialogActions,
  DialogContent,
  DialogTitle,
} from '@mui/material'
import type { ReleasePackage } from '../../api/releasePackages'
import { packageStatusLabel } from './packagePresentation'
import styles from './ReleasePackages.module.css'
import lifecycleStyles from './ReleasePackageLifecycle.module.css'

export function DeleteReleasePackageDialog({
  package: pkg,
  busy,
  error,
  onClose,
  onConfirm,
}: {
  package: ReleasePackage
  busy: boolean
  error: string
  onClose: () => void
  onConfirm: () => Promise<void>
}) {
  const titleRef = useRef<HTMLHeadingElement>(null)
  const closeRef = useRef<HTMLButtonElement>(null)

  useLayoutEffect(() => {
    if (busy) titleRef.current?.focus()
    else if (error) closeRef.current?.focus()
  }, [busy, error])

  return (
    <Dialog
      open
      onClose={() => {
        if (!busy) onClose()
      }}
      aria-labelledby="delete-release-package-title"
      fullWidth
      maxWidth="xs"
      disableRestoreFocus
    >
      <DialogTitle
        id="delete-release-package-title"
        ref={titleRef}
        tabIndex={-1}
      >
        确认删除发布包
      </DialogTitle>
      <DialogContent className={lifecycleStyles.deleteContent}>
        {error && <Alert severity="error">{error}</Alert>}
        <div className={lifecycleStyles.deleteIdentity}>
          <strong>{pkg.name || `发布包 #${pkg.id}`}</strong>
          <span className={styles.muted}>
            不可变发布包 #{pkg.id} · {packageStatusLabel(pkg.package_status)}
            {pkg.locked ? ' · 已锁定' : ''}
          </span>
        </div>
        <p className={lifecycleStyles.deleteWarning}>
          <strong>此操作不可撤销。</strong>
        </p>
        <p className={lifecycleStyles.deleteDescription}>
          将删除发布包记录、包内快照与 ZIP 下载缓存；不会删除源
          Jobs，也不会撤回其他 Workspace 已接收的 Share 材料。
        </p>
        {busy && (
          <p className={styles.status} role="status">
            <CircularProgress size={15} color="inherit" aria-hidden="true" />{' '}
            正在删除并等待服务端最终确认；请勿重复提交…
          </p>
        )}
      </DialogContent>
      <DialogActions>
        <Button
          ref={closeRef}
          variant="text"
          onClick={onClose}
          disabled={busy}
          autoFocus={!busy && !error}
        >
          {error ? '关闭' : '取消'}
        </Button>
        <Button
          variant="contained"
          color="error"
          onClick={() => void onConfirm()}
          disabled={busy || Boolean(pkg.locked)}
        >
          {busy ? '删除中…' : pkg.locked ? '已锁定，无法删除' : '删除'}
        </Button>
      </DialogActions>
    </Dialog>
  )
}
