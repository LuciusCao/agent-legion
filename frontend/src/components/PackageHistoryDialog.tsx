import { useEffect, useState } from 'react'
import {
  Alert,
  Button,
  Dialog,
  DialogActions,
  DialogContent,
  DialogTitle,
  useMediaQuery,
} from '@mui/material'
import type { ReleasePackage } from '../api/releasePackages'
import type { PackageShare } from '../api/packageShares'
import { toErrorMessage } from '../lib/queryError'
import { useWorkspaceAccess } from '../features/sharedResources/useWorkspaceAccess'
import { ReleasePackageDetails } from './packages/ReleasePackageDetails'
import { PackageHistoryList } from './packages/PackageHistoryList'
import {
  SharePackageDialog,
  shareSessionKey,
} from './packages/SharePackageDialog'
import { isReleasePackageTerminal } from './packages/releasePackageState'
import { useReleasePackageLifecycle } from './packages/useReleasePackageLifecycle'
import { ReleasePackageLifecycleFeedback } from './packages/ReleasePackageLifecycleFeedback'
import { DeleteReleasePackageDialog } from './packages/DeleteReleasePackageDialog'
import { usePackageHistoryEntries } from './packages/usePackageHistoryEntries'
import styles from './PackageHistoryDialog.module.css'
import releaseStyles from './packages/ReleasePackages.module.css'

interface Props {
  open: boolean
  onClose: () => void
  workspaceId: string
}

export function PackageHistoryDialog({ open, onClose, workspaceId }: Props) {
  const compact = useMediaQuery('(max-width:600px)')
  const access = useWorkspaceAccess(workspaceId, open)
  const { entries, setEntries, refreshing, loadError, load } =
    usePackageHistoryEntries(workspaceId)
  const [selectedId, setSelectedId] = useState<number | null>(null)
  const [sharePackage, setSharePackage] = useState<ReleasePackage | null>(null)
  const [receipts, setReceipts] = useState<Record<string, PackageShare>>({})

  const {
    pending,
    notice,
    deleteTarget,
    deleteError,
    runAction,
    requestDelete,
    confirmDelete,
    closeDelete,
    openPackage,
    backToList,
  } = useReleasePackageLifecycle({
    workspaceId,
    canEdit: access.canEdit,
    entries,
    setEntries,
    selectedId,
    setSelectedId,
    reload: load,
  })

  useEffect(() => {
    if (!open) return
    const timer = window.setTimeout(() => void load(), 0)
    return () => window.clearTimeout(timer)
  }, [load, open])

  const hasPendingPackage = entries.some(
    (entry) =>
      entry.detail?.kind === 'immutable' &&
      !isReleasePackageTerminal(entry.detail)
  )
  useEffect(() => {
    if (!open || !hasPendingPackage || pending) return
    const timer = window.setInterval(() => void load(), 2000)
    return () => window.clearInterval(timer)
  }, [hasPendingPackage, load, open, pending])

  const selectedEntry = entries.find(
    (entry) =>
      entry.detail?.id === selectedId && entry.detail.kind === 'immutable'
  )
  const selected = selectedEntry?.detail

  return (
    <>
      <Dialog
        open={open}
        aria-labelledby="package-history-title"
        onClose={pending ? undefined : onClose}
        maxWidth={selected ? 'lg' : 'md'}
        fullWidth
        fullScreen={compact}
      >
        <DialogTitle id="package-history-title" tabIndex={-1}>
          {selected ? `发布包 #${selected.id}` : '包历史'}
        </DialogTitle>
        <DialogContent className={releaseStyles.dialogContent}>
          {refreshing && entries.length > 0 && (
            <p className={releaseStyles.status} role="status">
              正在刷新包状态；慢响应期间保留当前结果…
            </p>
          )}
          {loadError !== null && (
            <Alert
              severity="error"
              action={
                <Button color="inherit" onClick={() => void load()}>
                  重试
                </Button>
              }
            >
              包历史加载失败：{toErrorMessage(loadError)}
            </Alert>
          )}
          {access.isViewer && (
            <Alert severity="info" sx={{ mb: 2 }}>
              来源只读成员可下载和分享不可变包；锁定、解锁、删除与失败项重试不可用。
            </Alert>
          )}
          <ReleasePackageLifecycleFeedback
            pending={pending}
            notice={notice}
            onRetry={(action) => {
              const pkg = entries.find(
                (entry) => entry.detail?.id === action.packageId
              )?.detail
              if (pkg) void runAction(action.action, pkg)
            }}
          />
          {selected ? (
            <>
              <Button onClick={backToList} sx={{ mb: 2 }}>
                返回包历史
              </Button>
              {selectedEntry?.error && (
                <Alert severity="warning" sx={{ mb: 2 }}>
                  本次包详情刷新失败，当前显示上次有效快照：
                  {toErrorMessage(selectedEntry.error)}
                </Alert>
              )}
              <ReleasePackageDetails
                workspaceId={workspaceId}
                package={selected}
                canEdit={access.canEdit}
                pending={pending}
                onShare={() => setSharePackage(selected)}
                onAction={(action) => void runAction(action, selected)}
                onDelete={() => requestDelete(selected)}
              />
            </>
          ) : (
            <>
              {refreshing && entries.length === 0 && !loadError && (
                <div className={styles.empty} role="status">
                  正在加载包历史与真实包类型…
                </div>
              )}
              {!refreshing && entries.length === 0 && !loadError && (
                <div className={styles.empty}>暂无打包记录</div>
              )}
              {entries.length > 0 && (
                <PackageHistoryList
                  entries={entries}
                  canEdit={access.canEdit}
                  workspaceId={workspaceId}
                  onRetry={() => void load()}
                  onOpen={openPackage}
                  pending={pending}
                  onReleaseAction={(pkg, action) => void runAction(action, pkg)}
                  onReleaseDelete={requestDelete}
                  onDelete={(id) =>
                    setEntries((current) =>
                      current.filter((item) => item.summary.id !== id)
                    )
                  }
                  onUpdate={(id, patch) =>
                    setEntries((current) =>
                      current.map((item) =>
                        item.summary.id === id
                          ? {
                              ...item,
                              summary: { ...item.summary, ...patch },
                              detail: item.detail
                                ? { ...item.detail, ...patch }
                                : null,
                            }
                          : item
                      )
                    )
                  }
                />
              )}
            </>
          )}
        </DialogContent>
        <DialogActions>
          <Button
            onClick={() => void load()}
            disabled={refreshing || pending !== null}
          >
            {refreshing ? '正在刷新…' : '刷新'}
          </Button>
          <Button onClick={onClose} variant="text" disabled={pending !== null}>
            关闭
          </Button>
        </DialogActions>
      </Dialog>
      {deleteTarget && (
        <DeleteReleasePackageDialog
          package={deleteTarget}
          busy={pending?.action === 'delete'}
          error={deleteError}
          onClose={closeDelete}
          onConfirm={confirmDelete}
        />
      )}
      {sharePackage?.kind === 'immutable' && (
        <SharePackageDialog
          workspaceId={workspaceId}
          package={sharePackage}
          receipts={receipts}
          onReceipt={(targetWorkspaceId, share) =>
            setReceipts((current) => ({
              ...current,
              [shareSessionKey(sharePackage.id, targetWorkspaceId)]: share,
            }))
          }
          onClose={() => setSharePackage(null)}
        />
      )}
    </>
  )
}
