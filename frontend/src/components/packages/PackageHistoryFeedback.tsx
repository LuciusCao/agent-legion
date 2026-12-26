import { Alert, Button } from '@mui/material'
import { toErrorMessage } from '../../lib/queryError'
import type { PackageHistoryEntry } from './packageHistoryTypes'
import type {
  PackageOpenOrigin,
  ReleasePackageNotice,
  ReleasePackagePendingAction,
  ReleasePackageRetryablePendingAction,
} from './releasePackageLifecycle'
import { ReleasePackageLifecycleFeedback } from './ReleasePackageLifecycleFeedback'
import { PackageHistoryCreationReceipt } from './PackageHistoryCreationReceipt'
import releaseStyles from './ReleasePackages.module.css'

export function PackageHistoryFeedback({
  workspaceId,
  entries,
  refreshing,
  loadError,
  onLoad,
  isViewer,
  showCreation,
  onOpenPackage,
  pending,
  notice,
  runResolvedAction,
}: {
  workspaceId: string
  entries: PackageHistoryEntry[]
  refreshing: boolean
  loadError: unknown
  onLoad: () => void
  isViewer: boolean
  showCreation: boolean
  onOpenPackage: (id: number, origin?: PackageOpenOrigin) => void
  pending: ReleasePackagePendingAction | null
  notice: ReleasePackageNotice | null
  runResolvedAction: (
    action: ReleasePackageRetryablePendingAction
  ) => Promise<void>
}) {
  return (
    <>
      {refreshing && entries.length > 0 && (
        <p className={releaseStyles.status} role="status">
          正在刷新包状态；慢响应期间保留当前结果…
        </p>
      )}
      {loadError !== null && (
        <Alert
          severity="error"
          action={
            <Button color="inherit" onClick={onLoad}>
              重试
            </Button>
          }
        >
          包历史加载失败：{toErrorMessage(loadError)}
        </Alert>
      )}
      {isViewer && (
        <Alert severity="info" sx={{ mb: 2 }}>
          来源只读成员可下载和分享不可变包；重命名、撤回、锁定、删除与失败项重试不可用。
        </Alert>
      )}
      {showCreation && (
        <PackageHistoryCreationReceipt
          workspaceId={workspaceId}
          onOpenPackage={onOpenPackage}
        />
      )}
      <ReleasePackageLifecycleFeedback
        pending={pending}
        notice={notice}
        onRetry={(action) => void runResolvedAction(action)}
      />
    </>
  )
}
