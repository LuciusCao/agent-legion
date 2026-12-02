import { useCallback, useEffect, useRef, useState } from 'react'
import {
  Alert,
  Button,
  Dialog,
  DialogActions,
  DialogContent,
  DialogTitle,
  useMediaQuery,
} from '@mui/material'
import { fetchWorkspacePackages } from '../api'
import {
  fetchReleasePackage,
  type ReleasePackage,
} from '../api/releasePackages'
import type { PackageShare } from '../api/packageShares'
import { toErrorMessage } from '../lib/queryError'
import { useWorkspaceAccess } from '../features/sharedResources/useWorkspaceAccess'
import { ReleasePackageDetails } from './packages/ReleasePackageDetails'
import {
  PackageHistoryList,
  type PackageHistoryEntry,
} from './packages/PackageHistoryList'
import {
  SharePackageDialog,
  shareSessionKey,
} from './packages/SharePackageDialog'
import { isReleasePackageTerminal } from './packages/releasePackageState'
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
  const [entries, setEntries] = useState<PackageHistoryEntry[]>([])
  const [refreshing, setRefreshing] = useState(false)
  const [loadError, setLoadError] = useState<unknown>(null)
  const [selectedId, setSelectedId] = useState<number | null>(null)
  const [sharePackage, setSharePackage] = useState<ReleasePackage | null>(null)
  const [receipts, setReceipts] = useState<Record<string, PackageShare>>({})
  const requestId = useRef(0)
  const loadingRef = useRef(false)

  const load = useCallback(async () => {
    if (loadingRef.current) return
    loadingRef.current = true
    const request = ++requestId.current
    setRefreshing(true)
    setLoadError(null)
    try {
      const data = await fetchWorkspacePackages(workspaceId)
      const details = await Promise.allSettled(
        data.packages.map((pkg) => fetchReleasePackage(workspaceId, pkg.id))
      )
      if (request !== requestId.current) return
      setEntries((current) => {
        const previousById = new Map(
          current.map((entry) => [entry.summary.id, entry.detail])
        )
        return data.packages.map((summary, index) => {
          const detail = details[index]
          return {
            summary,
            detail:
              detail.status === 'fulfilled'
                ? detail.value
                : (previousById.get(summary.id) ?? null),
            error: detail.status === 'rejected' ? detail.reason : null,
          }
        })
      })
    } catch (error) {
      if (request === requestId.current) setLoadError(error)
    } finally {
      loadingRef.current = false
      if (request === requestId.current) setRefreshing(false)
    }
  }, [workspaceId])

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
    if (!open || !hasPendingPackage) return
    const timer = window.setInterval(() => void load(), 2000)
    return () => window.clearInterval(timer)
  }, [hasPendingPackage, load, open])

  const selectedEntry = entries.find(
    (entry) =>
      entry.detail?.id === selectedId && entry.detail.kind === 'immutable'
  )
  const selected = selectedEntry?.detail

  return (
    <>
      <Dialog
        open={open}
        onClose={onClose}
        maxWidth={selected ? 'lg' : 'md'}
        fullWidth
        fullScreen={compact}
      >
        <DialogTitle>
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
              来源只读成员可下载和分享不可变包；Legacy 包的写操作不可用。
            </Alert>
          )}
          {selected ? (
            <>
              <Button onClick={() => setSelectedId(null)} sx={{ mb: 2 }}>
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
                onShare={() => setSharePackage(selected)}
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
                  onOpen={setSelectedId}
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
          <Button onClick={() => void load()} disabled={refreshing}>
            {refreshing ? '正在刷新…' : '刷新'}
          </Button>
          <Button onClick={onClose} variant="text">
            关闭
          </Button>
        </DialogActions>
      </Dialog>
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
