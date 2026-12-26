import { Chip, CircularProgress, IconButton } from '@mui/material'
import type { ReleasePackage } from '../../api/releasePackages'
import { formatBytes, formatRelativeTime } from '../../lib/formatters'
import { MaterialIcon } from '../MaterialIcon'
import { packageStatusLabel } from './packagePresentation'
import { releasePackageJobCounts } from './releasePackageCounts'
import {
  canDownloadReleasePackage,
  releasePackageActionId,
  type ReleasePackagePendingAction,
  type ReleasePackageRetryableAction,
} from './releasePackageLifecycle'
import styles from '../PackageHistoryDialog.module.css'
import releaseStyles from './ReleasePackages.module.css'
import lifecycleStyles from './ReleasePackageLifecycle.module.css'
import identityStyles from './PackageIdentity.module.css'
import { PackageIdCopyButton } from './PackageIdCopyButton'

export function ReleasePackageRow({
  package: pkg,
  canEdit,
  pending,
  onOpen,
  onAction,
  onDelete,
}: {
  package: ReleasePackage
  canEdit: boolean
  pending: ReleasePackagePendingAction | null
  onOpen: () => void
  onAction: (action: ReleasePackageRetryableAction) => void
  onDelete: () => void
}) {
  const counts = releasePackageJobCounts(pkg, [], false)
  const busy = pending !== null
  const ownAction = pending?.packageId === pkg.id ? pending.action : null
  const canDownload = canDownloadReleasePackage(pkg)
  const lockAction = pkg.locked ? 'unlock' : 'lock'
  const lockLabel = pkg.locked ? '解锁' : '锁定'
  return (
    <div className={lifecycleStyles.releaseRow}>
      <div className={identityStyles.idCell}>
        <PackageIdCopyButton packageId={pkg.id} />
      </div>
      <button
        id={releasePackageActionId('list', 'open', pkg.id)}
        type="button"
        className={lifecycleStyles.releaseItem}
        onClick={onOpen}
        disabled={busy}
      >
        <span className={styles.itemInfo}>
          <span className={releaseStyles.titleLine}>
            <span className={identityStyles.packageName}>
              {pkg.name || '未命名'}
            </span>
            <Chip size="small" label="不可变发布包" />
            <Chip
              size="small"
              variant="outlined"
              label={packageStatusLabel(pkg.package_status)}
            />
            {Boolean(pkg.locked) && <Chip size="small" label="已锁定" />}
          </span>
          <span className={styles.itemMeta}>
            {counts.succeeded ?? '—'} 成功 / {counts.failed ?? '—'} 失败 ·{' '}
            {formatBytes(pkg.size_bytes)} · {formatRelativeTime(pkg.created_at)}
          </span>
          <span className={releaseStyles.muted}>
            清单版本 {pkg.release_manifest_revision ?? '—'} · 查看
            Jobs、失败项、Hash 与下载
          </span>
        </span>
      </button>
      <div className={lifecycleStyles.rowActions}>
        {canEdit && (
          <IconButton
            id={releasePackageActionId('list', lockAction, pkg.id)}
            aria-label={`${lockLabel}发布包 #${pkg.id}`}
            title={`${lockLabel}发布包 #${pkg.id}`}
            onClick={() => onAction(lockAction)}
            disabled={busy}
            size="small"
          >
            {ownAction === lockAction ? (
              <CircularProgress size={18} color="inherit" />
            ) : (
              <MaterialIcon name={pkg.locked ? 'lock' : 'lock_open'} />
            )}
          </IconButton>
        )}
        <span
          title={
            canDownload
              ? `下载发布包 #${pkg.id}；锁定不影响下载`
              : `发布包 #${pkg.id} 尚未完成，不能下载`
          }
        >
          <IconButton
            id={releasePackageActionId('list', 'download', pkg.id)}
            aria-label={`下载发布包 #${pkg.id}`}
            onClick={() => onAction('download')}
            disabled={!canDownload || busy}
            size="small"
          >
            {ownAction === 'download' ? (
              <CircularProgress size={18} color="inherit" />
            ) : (
              <MaterialIcon name="download" />
            )}
          </IconButton>
        </span>
        {canEdit && (
          <span
            title={
              pkg.locked
                ? `发布包 #${pkg.id} 已锁定，无法删除`
                : `删除发布包 #${pkg.id} 前需要二次确认`
            }
          >
            <IconButton
              id={releasePackageActionId('list', 'delete', pkg.id)}
              aria-label={
                pkg.locked
                  ? `发布包 #${pkg.id} 已锁定，无法删除`
                  : `删除发布包 #${pkg.id}`
              }
              onClick={onDelete}
              disabled={Boolean(pkg.locked) || busy}
              size="small"
              sx={{ color: pkg.locked ? '#9ca3af' : '#ba1a1a' }}
            >
              <MaterialIcon name="delete" />
            </IconButton>
          </span>
        )}
      </div>
    </div>
  )
}
