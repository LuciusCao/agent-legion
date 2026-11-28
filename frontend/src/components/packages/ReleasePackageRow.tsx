import { Chip } from '@mui/material'
import type { ReleasePackage } from '../../api/releasePackages'
import { formatBytes, formatRelativeTime } from '../../lib/formatters'
import { packageStatusLabel } from './packagePresentation'
import styles from '../PackageHistoryDialog.module.css'
import releaseStyles from './ReleasePackages.module.css'

export function ReleasePackageRow({
  package: pkg,
  onOpen,
}: {
  package: ReleasePackage
  onOpen: () => void
}) {
  return (
    <button
      type="button"
      className={releaseStyles.releaseItem}
      onClick={onOpen}
    >
      <span className={styles.itemInfo}>
        <span className={releaseStyles.titleLine}>
          <span className={styles.itemName}>
            {pkg.name || `发布包 #${pkg.id}`}
          </span>
          <Chip size="small" label="不可变发布包" />
          <Chip
            size="small"
            variant="outlined"
            label={packageStatusLabel(pkg.package_status)}
          />
        </span>
        <span className={styles.itemMeta}>
          {pkg.succeeded_count ?? 0} 成功 / {pkg.failed_count ?? 0} 失败 ·{' '}
          {formatBytes(pkg.size_bytes)} · {formatRelativeTime(pkg.created_at)}
        </span>
        <span className={releaseStyles.muted}>
          清单版本 {pkg.release_manifest_revision ?? '—'} · 查看
          Jobs、失败项、Hash 与下载
        </span>
      </span>
    </button>
  )
}
