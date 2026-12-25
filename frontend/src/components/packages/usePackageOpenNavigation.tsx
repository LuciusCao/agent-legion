import { useCallback, useLayoutEffect, useRef, useState } from 'react'
import { Alert } from '@mui/material'
import {
  fetchReleasePackage,
  type ReleasePackage,
} from '../../api/releasePackages'
import { toErrorMessage } from '../../lib/queryError'
import type { PackageHistoryEntry } from './PackageHistoryList'
import type { PackageRefreshError } from './packageDetailRefresh'
import type { PackageOpenOrigin } from './releasePackageLifecycle'

type NavigationError = { id: number; error: unknown }

function focusDetail() {
  document.getElementById('release-package-detail-heading')?.focus()
}

export function usePackageOpenNavigation({
  open,
  workspaceId,
  entries,
  selectedId,
  setSelectedId,
  pending,
  activeQuery,
  loadingMore,
  clearNotice,
  refreshError,
  setExactDetail,
  recordOpenOrigin,
}: {
  open: boolean
  workspaceId: string
  entries: PackageHistoryEntry[]
  selectedId: number | null
  setSelectedId: (id: number | null) => void
  pending: boolean
  activeQuery: string
  loadingMore: boolean
  clearNotice: () => void
  refreshError: PackageRefreshError | null
  setExactDetail: (detail: ReleasePackage | null) => void
  recordOpenOrigin: (origin: PackageOpenOrigin) => void
}) {
  const [loadingId, setLoadingId] = useState<number | null>(null)
  const [navigationError, setNavigationError] =
    useState<NavigationError | null>(null)
  const openRequestRef = useRef(0)
  const openRef = useRef(open)
  const pendingRef = useRef(pending)
  useLayoutEffect(() => {
    openRef.current = open
    pendingRef.current = pending
    if (!open || pending) {
      const request = ++openRequestRef.current
      window.setTimeout(() => {
        if (request === openRequestRef.current) setLoadingId(null)
      }, 0)
    }
  }, [open, pending])

  const cancelNavigation = useCallback(() => {
    openRequestRef.current += 1
    setSelectedId(null)
    setExactDetail(null)
    setLoadingId(null)
    setNavigationError(null)
  }, [setExactDetail, setSelectedId])
  const activeQueryRef = useRef(activeQuery)
  useLayoutEffect(() => {
    const queryChanged = activeQueryRef.current !== activeQuery
    activeQueryRef.current = activeQuery
    if (loadingId === null || (!queryChanged && !loadingMore)) return
    openRequestRef.current += 1
    const timer = window.setTimeout(cancelNavigation, 0)
    return () => window.clearTimeout(timer)
  }, [activeQuery, cancelNavigation, loadingId, loadingMore])

  useLayoutEffect(() => {
    if (open && selectedId !== null) focusDetail()
  }, [open, selectedId])

  const openPackage = useCallback(
    async (id: number, origin: PackageOpenOrigin = 'list') => {
      if (pendingRef.current) return
      recordOpenOrigin(origin)
      const request = ++openRequestRef.current
      clearNotice()
      setNavigationError(null)
      setLoadingId(null)
      const loaded = entries.find(
        (entry) => entry.detail?.kind === 'immutable' && entry.detail.id === id
      )?.detail
      if (loaded) {
        setExactDetail(null)
        setSelectedId(id)
        return
      }
      setSelectedId(null)
      setExactDetail(null)
      setLoadingId(id)
      try {
        const detail = await fetchReleasePackage(workspaceId, id)
        if (
          request !== openRequestRef.current ||
          !openRef.current ||
          pendingRef.current
        ) {
          return
        }
        setSelectedId(id)
        setExactDetail(detail)
      } catch (error) {
        if (
          request !== openRequestRef.current ||
          !openRef.current ||
          pendingRef.current
        ) {
          return
        }
        setNavigationError({ id, error })
      } finally {
        if (request === openRequestRef.current) setLoadingId(null)
      }
    },
    [
      clearNotice,
      entries,
      recordOpenOrigin,
      setExactDetail,
      setSelectedId,
      workspaceId,
    ]
  )

  const navigationFeedback = (
    <>
      {loadingId !== null && (
        <p role="status">正在按编号读取发布包 #{loadingId}…</p>
      )}
      {navigationError && (
        <Alert severity="error">
          {(navigationError.error as { status?: unknown }).status === 404
            ? `未找到发布包 #${navigationError.id}，可能已删除或当前不可见。`
            : `发布包 #${navigationError.id} 读取失败：${toErrorMessage(navigationError.error)}`}
        </Alert>
      )}
      {refreshError !== null && (
        <Alert
          severity={
            (refreshError.error as { status?: unknown }).status === 404
              ? 'error'
              : 'warning'
          }
        >
          {(refreshError.error as { status?: unknown }).status === 404
            ? `发布包 #${refreshError.id} 已删除或当前不可见，已返回包历史。`
            : `发布包 #${refreshError.id} 本次包详情刷新失败，当前显示上次有效快照：${toErrorMessage(refreshError.error)}`}
        </Alert>
      )}
    </>
  )

  return { navigationFeedback, openPackage }
}
