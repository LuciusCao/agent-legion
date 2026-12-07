import { Alert, Button } from '@mui/material'
import type { ReleasePackage } from '../../api/releasePackages'
import type { WorkspacePackageItem } from '../../types/packageTypes'
import { toErrorMessage } from '../../lib/queryError'
import { LegacyPackageRow } from './LegacyPackageRow'
import { ReleasePackageRow } from './ReleasePackageRow'
import type {
  ReleasePackagePendingAction,
  ReleasePackageRetryableAction as RetryAction,
} from './releasePackageLifecycle'
import styles from '../PackageHistoryDialog.module.css'

export type PackageHistoryEntry = {
  summary: WorkspacePackageItem
  detail: ReleasePackage | null
  error: unknown | null
}

export function PackageHistoryList({
  entries,
  canEdit,
  workspaceId,
  onRetry,
  onDelete,
  onUpdate,
  onOpen,
  pending,
  onReleaseAction,
  onReleaseDelete,
}: {
  entries: PackageHistoryEntry[]
  canEdit: boolean
  workspaceId: string
  onRetry: () => void
  onDelete: (id: number) => void
  onUpdate: (id: number, patch: { name?: string; locked?: number }) => void
  onOpen: (id: number) => void
  pending: ReleasePackagePendingAction | null
  onReleaseAction: (pkg: ReleasePackage, action: RetryAction) => void
  onReleaseDelete: (pkg: ReleasePackage) => void
}) {
  return (
    <div className={styles.list}>
      {entries.map((entry) => {
        const pkg = entry.detail
        if (!pkg) {
          return (
            <div className={styles.item} key={entry.summary.id}>
              <div className={styles.itemInfo}>
                <span className={styles.itemName}>
                  {entry.summary.name || `包 #${entry.summary.id}`}
                </span>
                <Alert
                  severity="warning"
                  action={
                    <Button color="inherit" onClick={onRetry}>
                      重试
                    </Button>
                  }
                >
                  无法确认包类型与详情：{toErrorMessage(entry.error)}
                </Alert>
              </div>
            </div>
          )
        }
        if (pkg.kind !== 'immutable') {
          return (
            <LegacyPackageRow
              key={pkg.id}
              workspaceId={workspaceId}
              package={pkg}
              canEdit={canEdit}
              onDelete={onDelete}
              onUpdate={onUpdate}
            />
          )
        }
        return (
          <ReleasePackageRow
            key={pkg.id}
            package={pkg}
            canEdit={canEdit}
            pending={pending}
            onOpen={() => onOpen(pkg.id)}
            onAction={(action) => onReleaseAction(pkg, action)}
            onDelete={() => onReleaseDelete(pkg)}
          />
        )
      })}
    </div>
  )
}
