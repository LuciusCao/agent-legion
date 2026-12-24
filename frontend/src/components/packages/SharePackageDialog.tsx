import { useEffect, useRef, useState } from 'react'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import {
  Alert,
  Button,
  Dialog,
  DialogActions,
  DialogContent,
  DialogTitle,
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
  hasPendingRenewal,
  packageShareAttemptKey,
  renewPackageShareAttemptKey,
} from '../../lib/packageShareAttempts'
import { packageShareStorageKey } from '../../lib/packageShareAttemptStorage'
import { toErrorMessage } from '../../lib/queryError'
import { useAuthStore } from '../../stores/authStore'
import {
  useEditableWorkspaceTargets,
  useWorkspaceAccess,
} from '../../features/sharedResources/useWorkspaceAccess'
import { shareStatusLabel, shortHash } from './packagePresentation'
import { shareErrorMessage } from './packageShareErrors'
import { ShareTargetStatus } from './ShareTargetStatus'
import styles from './ReleasePackages.module.css'

export function shareSessionKey(packageId: number, targetWorkspaceId: string) {
  return `${packageId}:${targetWorkspaceId}`
}

type PendingShareCompletion = {
  targetId: string
  shareId: string
  generation: number
  renew: boolean
  previousId: string | undefined
}

function shareCompletionNotice(
  previousId: string | undefined,
  share: PackageShare,
  renew: boolean
) {
  return previousId === share.id
    ? '此前已分享至此 Workspace，本次返回同一分享，无需重复操作。'
    : renew
      ? '已创建显式新分享，目标 Workspace 已重新接收输入。'
      : '分享已完成。'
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
  const pendingCompletionRef = useRef<PendingShareCompletion | null>(null)
  const [error, setError] = useState<unknown>(null)
  const [notice, setNotice] = useState('')
  const [confirmNewShare, setConfirmNewShare] = useState(false)
  const [inputConfirmedAt, setInputConfirmedAt] = useState<number | null>(null)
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
  const inputConfirmed =
    !targetMissing &&
    targetConfirmation.dataUpdatedAt > 0 &&
    inputConfirmedAt === targetConfirmation.dataUpdatedAt

  useEffect(() => {
    if (!user) return
    let pending = pendingCompletionRef.current
    if (
      !pending &&
      (receipt?.status === 'pending' || receipt?.status === 'copying') &&
      hasPendingRenewal(
        packageShareStorageKey(user.id, workspaceId, pkg.id, targetId)
      )
    ) {
      pending = {
        targetId,
        shareId: receipt.id,
        generation: receipt.generation,
        renew: true,
        previousId: undefined,
      }
      pendingCompletionRef.current = pending
    }
    if (
      !pending ||
      pending.targetId !== targetId ||
      receipt?.status !== 'ready' ||
      receipt.id !== pending.shareId ||
      receipt.generation < pending.generation
    ) {
      return
    }
    pendingCompletionRef.current = null
    completePackageShareRenewal(user.id, workspaceId, pkg.id, targetId)
    setNotice(shareCompletionNotice(pending.previousId, receipt, pending.renew))
  }, [pkg.id, receipt, targetId, user, workspaceId])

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
    setInputConfirmedAt(null)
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
      await queryClient.cancelQueries({
        queryKey: ['package-share', workspaceId, pkg.id, response.share.id],
        exact: true,
      })
      queryClient.setQueryData(
        ['package-share', workspaceId, pkg.id, response.share.id],
        response
      )
      onReceipt(target.id, response.share)
      await queryClient.invalidateQueries({
        queryKey: ['package-share-targets', workspaceId, pkg.id],
      })
      if (response.share.status === 'ready') {
        pendingCompletionRef.current = null
        completePackageShareRenewal(user.id, workspaceId, pkg.id, target.id)
        setNotice(shareCompletionNotice(previous?.id, response.share, renew))
      } else if (
        response.share.status === 'pending' ||
        response.share.status === 'copying'
      ) {
        pendingCompletionRef.current = {
          targetId: target.id,
          shareId: response.share.id,
          generation: response.share.generation,
          renew,
          previousId: previous?.id,
        }
      }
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
          {pkg.name || '未命名'} · 发布包 #{pkg.id} · 不可变快照 ·{' '}
          {shortHash(pkg.package_manifest_hash)}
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
              setInputConfirmedAt(null)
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
            <ShareTargetStatus
              confirmation={targetConfirmation}
              receiptReady={receipt.status === 'ready'}
              targetMissing={targetMissing}
              targetAvailable={Boolean(target)}
              busy={busy}
              confirmNewShare={confirmNewShare}
              inputConfirmed={inputConfirmed}
              onConfirmationChange={(confirmed) =>
                setInputConfirmedAt(
                  confirmed ? targetConfirmation.dataUpdatedAt : null
                )
              }
              onBeginNewShare={beginNewShare}
              onStartNewShare={() => void startShare(true)}
            />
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
