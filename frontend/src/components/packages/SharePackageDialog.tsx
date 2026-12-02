import { useRef, useState } from 'react'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import {
  Alert,
  Button,
  Checkbox,
  Dialog,
  DialogActions,
  DialogContent,
  DialogTitle,
  FormControlLabel,
} from '@mui/material'
import {
  confirmPackageShareTarget,
  fetchPackageShare,
  PackageShareTargetMissingError,
  shareReleasePackage,
  type PackageShare,
} from '../../api/packageShares'
import type { ReleasePackage } from '../../api/releasePackages'
import {
  completePackageShareRenewal,
  packageShareAttemptKey,
  renewPackageShareAttemptKey,
} from '../../lib/packageShareAttempts'
import { toErrorMessage } from '../../lib/queryError'
import { useAuthStore } from '../../stores/authStore'
import {
  useEditableWorkspaceTargets,
  useWorkspaceAccess,
} from '../../features/sharedResources/useWorkspaceAccess'
import { shareStatusLabel, shortHash } from './packagePresentation'
import { shareErrorMessage } from './packageShareErrors'
import styles from './ReleasePackages.module.css'

export function shareSessionKey(packageId: number, targetWorkspaceId: string) {
  return `${packageId}:${targetWorkspaceId}`
}

export function SharePackageDialog({
  workspaceId,
  package: pkg,
  receipts,
  onReceipt,
  onClose,
}: {
  workspaceId: string
  package: ReleasePackage
  receipts: Record<string, PackageShare>
  onReceipt: (targetWorkspaceId: string, share: PackageShare) => void
  onClose: () => void
}) {
  const user = useAuthStore((state) => state.user)
  const queryClient = useQueryClient()
  const sourceAccess = useWorkspaceAccess(workspaceId)
  const targets = useEditableWorkspaceTargets(workspaceId)
  const [selectedId, setSelectedId] = useState('')
  const [busy, setBusy] = useState(false)
  const busyRef = useRef(false)
  const [error, setError] = useState<unknown>(null)
  const [notice, setNotice] = useState('')
  const [confirmNewShare, setConfirmNewShare] = useState(false)
  const [inputConfirmed, setInputConfirmed] = useState(false)
  const targetId = targets.workspaces.some((item) => item.id === selectedId)
    ? selectedId
    : (targets.workspaces[0]?.id ?? '')
  const target = targets.workspaces.find((item) => item.id === targetId)
  const storedReceipt = receipts[shareSessionKey(pkg.id, targetId)]
  const shareQuery = useQuery({
    queryKey: ['package-share', workspaceId, pkg.id, storedReceipt?.id],
    queryFn: ({ signal }) =>
      fetchPackageShare(workspaceId, pkg.id, storedReceipt!.id, signal),
    enabled: Boolean(storedReceipt),
    refetchInterval: (query) => {
      const status = query.state.data?.share.status ?? storedReceipt?.status
      return status === 'pending' || status === 'copying' ? 1500 : false
    },
  })
  const receipt = shareQuery.data?.share ?? storedReceipt
  const targetConfirmation = useQuery({
    queryKey: [
      'package-share-target',
      targetId,
      receipt?.id,
      receipt?.generation,
      receipt,
    ],
    queryFn: ({ signal }) =>
      confirmPackageShareTarget(targetId, receipt!, signal),
    enabled: receipt?.status === 'ready',
    retry: false,
  })
  const targetMissing =
    targetConfirmation.error instanceof PackageShareTargetMissingError
  const permissionPending =
    targets.isLoading || (!sourceAccess.isAdmin && sourceAccess.isLoading)

  const beginNewShare = () => {
    if (!target || !user || busyRef.current) return
    renewPackageShareAttemptKey(user.id, workspaceId, pkg.id, target.id)
    setError(null)
    setNotice('')
    setConfirmNewShare(true)
  }

  const startShare = async (renew = false) => {
    if (!target || busyRef.current || !user) return
    busyRef.current = true
    setBusy(true)
    setError(null)
    setNotice('')
    setConfirmNewShare(false)
    setInputConfirmed(false)
    const previous = receipt
    const idempotencyKey = packageShareAttemptKey(
      user.id,
      workspaceId,
      pkg.id,
      target.id
    )
    try {
      const response = await shareReleasePackage(
        workspaceId,
        pkg.id,
        target.id,
        idempotencyKey
      )
      queryClient.setQueryData(
        ['package-share', workspaceId, pkg.id, response.share.id],
        response
      )
      onReceipt(target.id, response.share)
      if (renew) {
        completePackageShareRenewal(user.id, workspaceId, pkg.id, target.id)
      }
      setNotice(
        previous?.id === response.share.id
          ? '此前已分享至此 Workspace，本次返回同一分享，无需重复操作。'
          : renew
            ? '已创建显式新分享，目标 Workspace 已重新接收输入。'
            : '分享已完成。'
      )
    } catch (shareError) {
      setError(shareError)
      if (renew) setConfirmNewShare(true)
    } finally {
      busyRef.current = false
      setBusy(false)
    }
  }

  return (
    <Dialog
      open
      onClose={() => {
        if (!busy) onClose()
      }}
      fullWidth
      maxWidth="sm"
      disableEscapeKeyDown={busy}
    >
      <DialogTitle>Share to Workspace</DialogTitle>
      <DialogContent>
        <p className={styles.muted}>
          发布包 #{pkg.id} · 不可变快照 · {shortHash(pkg.package_manifest_hash)}
        </p>
        <p className={styles.freezeNote}>
          只分享包内已冻结的可用 artifacts；失败项与源 Job
          后续重跑不会进入目标。
        </p>
        {sourceAccess.isViewer && (
          <Alert severity="info" sx={{ mb: 2 }}>
            你在来源 Workspace
            为只读成员，可以读取并分享此包；目标仍需编辑权限。
          </Alert>
        )}
        {sourceAccess.error && !sourceAccess.isAdmin && (
          <Alert severity="warning" sx={{ mb: 2 }}>
            来源权限状态暂时无法刷新；服务端仍会逐次校验来源读取权限。
          </Alert>
        )}
        {permissionPending && (
          <p className={styles.status} role="status">
            正在确认来源读取与目标写入权限…
          </p>
        )}
        {targets.error && (
          <Alert severity="error" sx={{ mb: 2 }}>
            目标 Workspace 与权限加载失败：{toErrorMessage(targets.error)}
          </Alert>
        )}

        <label className={styles.field}>
          目标 Workspace
          <select
            aria-label="目标 Workspace"
            className={styles.select}
            value={targetId}
            disabled={busy || targets.isLoading}
            onChange={(event) => {
              setSelectedId(event.target.value)
              setError(null)
              setNotice('')
              setConfirmNewShare(false)
              setInputConfirmed(false)
            }}
          >
            {targets.workspaces.length === 0 && (
              <option value="">没有可编辑的其他 Workspace</option>
            )}
            {targets.workspaces.map((workspace) => (
              <option key={workspace.id} value={workspace.id}>
                {workspace.name}（{workspace.id}）
              </option>
            ))}
          </select>
        </label>
        <p className={styles.muted}>
          只列出你有编辑权限的目标；可见不等于可写。
        </p>

        {receipt && (
          <section className={styles.shareReceipt} aria-label="分享状态">
            <div className={styles.titleLine}>
              <h3>{shareStatusLabel(receipt.status)}</h3>
              <span className={styles.muted}>Share ID {receipt.id}</span>
            </div>
            <p className={styles.muted}>
              目标：{target?.name ?? receipt.target_workspace_id} · 代次{' '}
              {receipt.generation} · 包 Hash{' '}
              {shortHash(receipt.package_manifest_hash)}
            </p>
            {shareQuery.error && (
              <Alert
                severity="error"
                action={
                  <Button
                    color="inherit"
                    onClick={() => void shareQuery.refetch()}
                  >
                    重试
                  </Button>
                }
              >
                分享状态刷新失败，当前显示上次回执：
                {toErrorMessage(shareQuery.error)}
              </Alert>
            )}
            {receipt.error_message && (
              <Alert severity="error">{receipt.error_message}</Alert>
            )}
            {(receipt.status === 'pending' || receipt.status === 'copying') && (
              <p className={styles.status} role="status">
                服务端正在复制并发布输入，分享状态会自动刷新…
              </p>
            )}
            {receipt.status === 'ready' && (
              <Button
                size="small"
                onClick={() => void targetConfirmation.refetch()}
                disabled={targetConfirmation.isFetching || busy}
              >
                {targetConfirmation.isFetching
                  ? '正在检查接收状态…'
                  : '重新检查接收状态'}
              </Button>
            )}
            {targetConfirmation.isLoading && (
              <p className={styles.status} role="status">
                正在确认目标 Workspace 已接收输入；慢响应期间保留此分享状态…
              </p>
            )}
            {targetConfirmation.data && (
              <div>
                <Alert severity="success">
                  目标已接收 {targetConfirmation.data.jobCount} 个来源 Jobs 的{' '}
                  {targetConfirmation.data.fileCount} 个文件。
                </Alert>
                <FormControlLabel
                  control={
                    <Checkbox
                      checked={inputConfirmed}
                      onChange={(event) =>
                        setInputConfirmed(event.target.checked)
                      }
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
            {targetConfirmation.error && !targetMissing && (
              <Alert
                severity="error"
                action={
                  <Button
                    color="inherit"
                    onClick={() => void targetConfirmation.refetch()}
                  >
                    重试
                  </Button>
                }
              >
                无法确认目标接收状态：{toErrorMessage(targetConfirmation.error)}
              </Alert>
            )}
            {targetMissing && (
              <Alert severity="warning">
                目标 Workspace
                中此次分享的输入已被删除。重复分享不会自动恢复；如确需重新接收，请显式创建新分享。
                {!confirmNewShare && (
                  <Button
                    color="inherit"
                    onClick={beginNewShare}
                    disabled={busy}
                  >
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
                  onClick={() => void startShare(true)}
                  disabled={busy || !target}
                >
                  {busy ? '正在创建新分享…' : '确认创建新分享'}
                </Button>
              </div>
            )}
          </section>
        )}

        {notice && (
          <Alert severity="success" sx={{ mt: 2 }} role="status">
            {notice}
          </Alert>
        )}
        {error !== null && (
          <Alert severity="error" sx={{ mt: 2 }} role="alert">
            {shareErrorMessage(error)}
          </Alert>
        )}
        {busy && (
          <p className={styles.status} role="status">
            正在分享并校验目标输入…请求在服务端继续时不会提供假取消。
          </p>
        )}
      </DialogContent>
      <DialogActions>
        <Button onClick={onClose} disabled={busy}>
          关闭
        </Button>
        {!targetMissing && (
          <Button
            variant="contained"
            onClick={() => void startShare()}
            disabled={
              busy || !target || permissionPending || Boolean(targets.error)
            }
          >
            {busy
              ? '正在分享…'
              : receipt
                ? '再次 Share to Workspace'
                : 'Share to Workspace'}
          </Button>
        )}
      </DialogActions>
    </Dialog>
  )
}
