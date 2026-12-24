import { useState } from 'react'
import { Alert, Button } from '@mui/material'
import type { ReleasePackage } from '../../api/releasePackages'
import { toErrorMessage } from '../../lib/queryError'
import type { usePackageHistoryEntriesQuery } from './usePackageHistoryEntriesQuery'
import { LegacyPackageRow } from './LegacyPackageRow'
import { ReleasePackageRow } from './ReleasePackageRow'
import { PackageHistorySearch } from './PackageHistorySearch'
import { PackageIdCopyButton } from './PackageIdCopyButton'
import { RenamePackageDialog } from './RenamePackageDialog'
import type { PackageHistoryEntry } from './packageHistoryTypes'
import type {
  ReleasePackagePendingAction,
  ReleasePackageRetryableAction as RetryAction,
} from './releasePackageLifecycle'
import styles from '../PackageHistoryDialog.module.css'
import identityStyles from './PackageIdentity.module.css'

export function PackageHistoryListView({
  entries,
  canEdit,
  workspaceId,
  search,
  onRetry,
  onDelete,
  onUpdate,
  onOpen,
  onRename,
  pending,
  onReleaseAction,
  onReleaseDelete,
}: {
  entries: PackageHistoryEntry[]
  canEdit: boolean
  workspaceId: string
  search: ReturnType<typeof usePackageHistoryEntriesQuery>['search']
  onRetry: () => void
  onDelete: (id: number) => void
  onUpdate: (id: number, patch: { name?: string; locked?: number }) => void
  onOpen: (id: number) => void
  onRename: (pkg: ReleasePackage, name: string) => Promise<void>
  pending: ReleasePackagePendingAction | null
  onReleaseAction: (pkg: ReleasePackage, action: RetryAction) => void
  onReleaseDelete: (pkg: ReleasePackage) => void
}) {
  const [renameTarget, setRenameTarget] = useState<ReleasePackage | null>(null)
  return (
    <>
      <PackageHistorySearch search={search} count={entries.length} />
      {entries.length === 0 && search.activeQuery ? (
        <div className={styles.empty}>
          没有匹配的发布包。可粘贴完整 #编号，或改用当前批次名关键词。
        </div>
      ) : (
        <div className={styles.list}>
          {entries.map((entry) => {
            const pkg = entry.detail
            if (!pkg) {
              return (
                <div className={styles.item} key={entry.summary.id}>
                  <PackageIdCopyButton packageId={entry.summary.id} />
                  <div className={styles.itemInfo}>
                    <span className={identityStyles.packageName}>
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
                  onRename={() => setRenameTarget(pkg)}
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
      )}
      {renameTarget && (
        <RenamePackageDialog
          key={renameTarget.id}
          package={renameTarget}
          onRename={onRename}
          onClose={() => setRenameTarget(null)}
        />
      )}
    </>
  )
}
