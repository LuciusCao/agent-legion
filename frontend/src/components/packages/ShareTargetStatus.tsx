import type { UseQueryResult } from '@tanstack/react-query'
import { Alert, Button, Checkbox, FormControlLabel } from '@mui/material'
import type { PackageShareTargetConfirmation } from '../../api/packageShares'
import { toErrorMessage } from '../../lib/queryError'
import styles from './ReleasePackages.module.css'

export function ShareTargetStatus({
  confirmation,
  receiptReady,
  targetMissing,
  targetAvailable,
  busy,
  confirmNewShare,
  inputConfirmed,
  onConfirmationChange,
  onBeginNewShare,
  onStartNewShare,
}: {
  confirmation: UseQueryResult<PackageShareTargetConfirmation>
  receiptReady: boolean
  targetMissing: boolean
  targetAvailable: boolean
  busy: boolean
  confirmNewShare: boolean
  inputConfirmed: boolean
  onConfirmationChange: (confirmed: boolean) => void
  onBeginNewShare: () => void
  onStartNewShare: () => void
}) {
  return (
    <>
      {receiptReady && (
        <Button
          size="small"
          onClick={() => void confirmation.refetch()}
          disabled={confirmation.isFetching || busy}
        >
          {confirmation.isFetching ? '正在检查接收状态…' : '重新检查接收状态'}
        </Button>
      )}
      {confirmation.isLoading && (
        <p className={styles.status} role="status">
          正在确认目标 Workspace 已接收输入；慢响应期间保留此分享状态…
        </p>
      )}
      {confirmation.data && !targetMissing && (
        <div>
          <Alert severity="success">
            目标已接收 {confirmation.data.jobCount} 个来源 Jobs 的{' '}
            {confirmation.data.fileCount} 个文件。
          </Alert>
          <FormControlLabel
            control={
              <Checkbox
                checked={inputConfirmed}
                onChange={(event) => onConfirmationChange(event.target.checked)}
              />
            }
            label="我确认这些冻结输入已在目标 Workspace 接收，可用于后续运行"
          />
          {inputConfirmed && (
            <p role="status" className={styles.successText}>
              已确认目标接收输入。
            </p>
          )}
        </div>
      )}
      {confirmation.error && !targetMissing && (
        <Alert
          severity="error"
          action={
            <Button color="inherit" onClick={() => void confirmation.refetch()}>
              重试
            </Button>
          }
        >
          无法确认目标接收状态：{toErrorMessage(confirmation.error)}
        </Alert>
      )}
      {targetMissing && (
        <Alert severity="warning">
          目标 Workspace
          中此次分享的输入已被删除。重复分享不会自动恢复；如确需重新接收，请显式创建新分享。
          {!confirmNewShare && (
            <Button color="inherit" onClick={onBeginNewShare} disabled={busy}>
              显式创建新分享
            </Button>
          )}
        </Alert>
      )}
      {confirmNewShare && (
        <div className={styles.confirmNewShare}>
          <p>
            这将使用新的分享请求，在目标中重新创建接收输入，不会复活旧分享。
          </p>
          <Button
            variant="contained"
            color="warning"
            onClick={onStartNewShare}
            disabled={busy || !targetAvailable}
          >
            {busy ? '正在创建新分享…' : '确认创建新分享'}
          </Button>
        </div>
      )}
    </>
  )
}
