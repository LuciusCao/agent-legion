import { Alert, Button, CircularProgress } from '@mui/material'
import {
  releasePackageActionLabels,
  type ReleasePackageNotice,
  type ReleasePackagePendingAction,
  type ReleasePackageRetryablePendingAction,
} from './releasePackageLifecycle'
import styles from './ReleasePackages.module.css'
import lifecycleStyles from './ReleasePackageLifecycle.module.css'

export function ReleasePackageLifecycleFeedback({
  pending,
  notice,
  onRetry,
}: {
  pending: ReleasePackagePendingAction | null
  notice: ReleasePackageNotice | null
  onRetry: (action: ReleasePackageRetryablePendingAction) => void
}) {
  return (
    <>
      {pending && pending.action !== 'delete' && (
        <p
          id="release-package-action-status"
          className={`${styles.status} ${lifecycleStyles.focusableStatus}`}
          role="status"
          aria-live="polite"
          tabIndex={-1}
        >
          <CircularProgress size={15} color="inherit" aria-hidden="true" />{' '}
          {pending.action === 'retry'
            ? `正在根据发布包 #${pending.packageId} 的失败 Jobs 创建新包`
            : `正在${releasePackageActionLabels[pending.action]}发布包 #${pending.packageId}`}
          ，请等待服务端结果…
        </p>
      )}
      {notice && (
        <Alert
          id="release-package-action-result"
          className={lifecycleStyles.focusableStatus}
          severity={notice.severity}
          role={notice.severity === 'error' ? 'alert' : 'status'}
          tabIndex={-1}
          action={
            notice.retry ? (
              <Button
                id="release-package-action-retry"
                color="inherit"
                onClick={() => onRetry(notice.retry!)}
              >
                重试
              </Button>
            ) : undefined
          }
        >
          {notice.message}
        </Alert>
      )}
    </>
  )
}
