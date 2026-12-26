import { useState } from 'react'
import { IconButton } from '@mui/material'
import { deleteWorkspacePackage, updateWorkspacePackage } from '../../api'
import type { ReleasePackage } from '../../api/releasePackages'
import { triggerDownload } from '../../lib/download'
import { formatBytes, formatRelativeTime } from '../../lib/formatters'
import { toErrorMessage } from '../../lib/queryError'
import { MaterialIcon } from '../MaterialIcon'
import { PackageIdCopyButton } from './PackageIdCopyButton'
import styles from '../PackageHistoryDialog.module.css'
import releaseStyles from './ReleasePackages.module.css'
import identityStyles from './PackageIdentity.module.css'

export function LegacyPackageRow({
  workspaceId,
  package: pkg,
  canEdit,
  onDelete,
  onUpdate,
  onRename,
}: {
  workspaceId: string
  package: ReleasePackage
  canEdit: boolean
  onDelete: (id: number) => void
  onUpdate: (id: number, patch: { name?: string; locked?: number }) => void
  onRename: () => void
}) {
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<unknown>(null)

  const run = async (action: () => Promise<void>) => {
    if (busy) return
    setBusy(true)
    setError(null)
    try {
      await action()
    } catch (actionError) {
      setError(actionError)
    } finally {
      setBusy(false)
    }
  }

  const download = () =>
    run(async () => {
      const filename = pkg.path.split('/').pop()
      if (!filename) throw new Error('包文件名不可用')
      await triggerDownload(
        `/api/workspaces/${encodeURIComponent(workspaceId)}/packages/${encodeURIComponent(filename)}`
      )
    })

  return (
    <div className={styles.item}>
      <div className={identityStyles.idCell}>
        <PackageIdCopyButton packageId={pkg.id} />
      </div>
      <div className={styles.itemInfo}>
        <div className={releaseStyles.titleLine}>
          {canEdit ? (
            <button
              type="button"
              className={`${releaseStyles.nameButton} ${identityStyles.packageName}`}
              onClick={onRename}
              title="点击重命名"
              aria-label={`重命名 Legacy 包 #${pkg.id}`}
            >
              {pkg.name || '未命名（历史包）'}
            </button>
          ) : (
            <span className={identityStyles.packageName}>
              {pkg.name || '未命名（历史包）'}
            </span>
          )}
          <span className={releaseStyles.kind}>Legacy 包</span>
        </div>
        <span className={styles.itemMeta}>
          {pkg.video_count} 个任务 · {formatBytes(pkg.size_bytes)} ·{' '}
          {formatRelativeTime(pkg.created_at)}
        </span>
        <span className={releaseStyles.muted}>
          历史包格式，不含不可变发布与分享能力；可重命名或清除显示名。
        </span>
        {error !== null && (
          <span role="alert" className={releaseStyles.failureText}>
            {toErrorMessage(error)}
          </span>
        )}
      </div>
      <div className={styles.itemActions}>
        {canEdit && (
          <IconButton
            onClick={() =>
              void run(async () => {
                const locked = !pkg.locked
                await updateWorkspacePackage(workspaceId, pkg.id, { locked })
                onUpdate(pkg.id, { locked: locked ? 1 : 0 })
              })
            }
            title={pkg.locked ? '解锁' : '锁定'}
            size="small"
            disabled={busy}
          >
            <MaterialIcon name={pkg.locked ? 'lock' : 'lock_open'} />
          </IconButton>
        )}
        <IconButton
          onClick={() => void download()}
          title="下载"
          size="small"
          disabled={busy}
        >
          <MaterialIcon name="download" />
        </IconButton>
        {canEdit && (
          <IconButton
            disabled={Boolean(pkg.locked) || busy}
            onClick={() => {
              if (!window.confirm('确定要删除这个 Legacy 包吗？')) return
              void run(async () => {
                await deleteWorkspacePackage(workspaceId, pkg.id)
                onDelete(pkg.id)
              })
            }}
            title={pkg.locked ? '已锁定，无法删除' : '删除'}
            size="small"
            sx={{ color: pkg.locked ? '#9ca3af' : '#ba1a1a' }}
          >
            <MaterialIcon name="delete" />
          </IconButton>
        )}
      </div>
    </div>
  )
}
