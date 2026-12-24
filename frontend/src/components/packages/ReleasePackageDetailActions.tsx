import { Button, CircularProgress } from '@mui/material'
import type { ReleasePackage } from '../../api/releasePackages'
import {
  canDownloadReleasePackage,
  releasePackageActionId,
  type ReleasePackagePendingAction,
  type ReleasePackageRetryableAction,
} from './releasePackageLifecycle'
import styles from './ReleasePackages.module.css'

export function ReleasePackageDetailActions({
  package: pkg,
  canEdit,
  hasFailedJobs,
  pending,
  onShare,
  onAction,
  onDelete,
  onRename,
}: {
  package: ReleasePackage
  canEdit: boolean
  hasFailedJobs: boolean
  pending: ReleasePackagePendingAction | null
  onShare: () => void
  onAction: (action: ReleasePackageRetryableAction) => void
  onDelete: () => void
  onRename: () => void
}) {
  const canDownload = canDownloadReleasePackage(pkg)
  const busy = pending !== null
  const ownAction = pending?.packageId === pkg.id ? pending.action : null
  const lockAction = pkg.locked ? 'unlock' : 'lock'
  return (
    <div className={styles.detailActions} aria-label="发布包详情操作">
      <Button
        id={releasePackageActionId('detail', 'download', pkg.id)}
        variant="outlined"
        title={canDownload ? '下载 ZIP；锁定不影响下载' : '包尚未完成'}
        onClick={() => onAction('download')}
        disabled={!canDownload || busy}
      >
        {ownAction === 'download' && (
          <CircularProgress size={16} color="inherit" />
        )}
        {ownAction === 'download' ? '正在准备下载…' : '下载'}
      </Button>
      <Button
        id={releasePackageActionId('detail', 'share', pkg.id)}
        variant="contained"
        title="目标 Workspace 需编辑权限；锁定不影响 Share"
        onClick={onShare}
        disabled={!pkg.shareable || busy}
      >
        Share to Workspace
      </Button>
      {canEdit && (
        <Button
          id={releasePackageActionId('detail', 'rename', pkg.id)}
          variant="outlined"
          onClick={onRename}
          disabled={busy}
        >
          重命名
        </Button>
      )}
      {canEdit && hasFailedJobs && (
        <Button
          id={releasePackageActionId('detail', 'retry', pkg.id)}
          variant="outlined"
          title="仅以失败 Jobs 的当前源快照创建新包；不改写原包"
          onClick={() => onAction('retry')}
          disabled={busy}
        >
          {ownAction === 'retry' && (
            <CircularProgress size={16} color="inherit" />
          )}
          {ownAction === 'retry' ? '正在重试…' : '重试失败 Jobs'}
        </Button>
      )}
      {canEdit && (
        <Button
          id={releasePackageActionId('detail', lockAction, pkg.id)}
          variant="outlined"
          onClick={() => onAction(lockAction)}
          disabled={busy}
        >
          {ownAction === lockAction && (
            <CircularProgress size={16} color="inherit" />
          )}
          {ownAction === lockAction
            ? `正在${pkg.locked ? '解锁' : '锁定'}…`
            : pkg.locked
              ? '解锁'
              : '锁定'}
        </Button>
      )}
      {canEdit && (
        <Button
          id={releasePackageActionId('detail', 'delete', pkg.id)}
          variant="outlined"
          color="error"
          title={pkg.locked ? '已锁定，无法删除' : '删除前需要二次确认'}
          onClick={onDelete}
          disabled={Boolean(pkg.locked) || busy}
        >
          {pkg.locked ? '已锁定，无法删除' : '删除'}
        </Button>
      )}
    </div>
  )
}
