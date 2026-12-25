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
import { toErrorMessage } from '../lib/queryError'
import { useWorkspaceAccess } from '../features/sharedResources/useWorkspaceAccess'
import { ReleasePackageDetails } from './packages/ReleasePackageDetails'
import { PackageHistoryList } from './packages/PackageHistoryList'
import { PackageShareDialogHost } from './packages/PackageShareDialogHost'
import { isReleasePackageTerminal } from './packages/releasePackageState'
import { useReleasePackageLifecycle } from './packages/useReleasePackageLifecycle'
import { PackageHistoryFeedback } from './packages/PackageHistoryFeedback'
import { DeleteReleasePackageDialog } from './packages/DeleteReleasePackageDialog'
import { usePackageHistoryEntries } from './packages/usePackageHistoryEntries'
import { usePackageRename } from './packages/usePackageRename'
import { usePackageOpenNavigation } from './packages/usePackageOpenNavigation'
import { usePackageSelectedDetail } from './packages/usePackageSelectedDetail'
import { PackageHistoryTitle } from './packages/PackageHistoryTitle'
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
  const { entries, setEntries, refreshing, loadError, load, search } =
    usePackageHistoryEntries(workspaceId)
  const [selectedId, setSelectedId] = useState<number | null>(null)
  const [sharePackageId, setSharePackageId] = useState<number | null>(null)
  const detail = usePackageSelectedDetail({
    open,
    workspaceId,
    selectedId,
    entries,
  })
  const {
    pending,
    notice,
    deleteTarget,
    deleteError,
    runAction,
    runResolvedAction,
    requestDelete,
    confirmDelete,
    closeDelete,
    clearNotice,
    backToList,
  } = useReleasePackageLifecycle({
    workspaceId,
    canEdit: access.canEdit,
    onPackagePatched: (id, patch) => detail.updateSelectedDetail(id, patch),
    ...detail.lifecycle,
    setEntries,
    selectedId,
    setSelectedId,
    reload: load,
  })

  const renamePackage = usePackageRename({
    workspaceId,
    setEntries,
    reload: load,
    onUpdated: (id, name) => detail.updateSelectedDetail(id, { name }),
  })
  const { navigationFeedback, openPackage } = usePackageOpenNavigation({
    open,
    workspaceId,
    entries,
    selectedId,
    setSelectedId,
    pending: pending !== null,
    activeQuery: search.activeQuery,
    loadingMore: search.loadingMore,
    clearNotice,
    ...detail.navigation,
  })

  useEffect(() => {
    if (!open) return
    const timer = window.setTimeout(() => void load(true), 0)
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

  const selected = detail.selectedPackage

  return (
    <>
      <Dialog
        open={open}
        aria-labelledby="package-history-title-text"
        onClose={pending ? undefined : onClose}
        maxWidth={selected ? 'lg' : 'md'}
        fullWidth
        fullScreen={compact}
      >
        <DialogTitle id="package-history-title" tabIndex={-1}>
          <PackageHistoryTitle selected={selected} />
        </DialogTitle>
        <DialogContent className={releaseStyles.dialogContent}>
          <PackageHistoryFeedback
            workspaceId={workspaceId}
            entries={entries}
            refreshing={refreshing}
            loadError={loadError}
            onLoad={() => void load()}
            isViewer={access.isViewer}
            showCreation={!selected}
            onOpenPackage={openPackage}
            pending={pending}
            notice={notice}
            runResolvedAction={runResolvedAction}
          />
          {navigationFeedback}
          {selected ? (
            <>
              <Button onClick={backToList} sx={{ mb: 2 }}>
                返回包历史
              </Button>
              {detail.selectedEntryError && (
                <Alert severity="warning" sx={{ mb: 2 }}>
                  本次包详情刷新失败，当前显示上次有效快照：
                  {toErrorMessage(detail.selectedEntryError)}
                </Alert>
              )}
              <ReleasePackageDetails
                workspaceId={workspaceId}
                package={selected}
                canEdit={access.canEdit}
                pending={pending}
                onShare={() => setSharePackageId(selected.id)}
                onAction={(action) => void runAction(action, selected)}
                onDelete={() => requestDelete(selected)}
                onRename={renamePackage}
              />
            </>
          ) : (
            <>
              {refreshing && entries.length === 0 && !loadError && (
                <div className={styles.empty} role="status">
                  正在加载包历史与真实包类型…
                </div>
              )}
              {!refreshing &&
                entries.length === 0 &&
                !loadError &&
                !search.activeQuery && (
                  <div className={styles.empty}>暂无打包记录</div>
                )}
              {(entries.length > 0 || search.activeQuery) && (
                <PackageHistoryList
                  entries={entries}
                  canEdit={access.canEdit}
                  workspaceId={workspaceId}
                  search={search}
                  onRename={renamePackage}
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
      <PackageShareDialogHost
        workspaceId={workspaceId}
        packageId={sharePackageId}
        entries={detail.shareEntries}
        onClose={() => setSharePackageId(null)}
      />
    </>
  )
}
