import {
  useCallback,
  useEffect,
  useLayoutEffect,
  useRef,
  useState,
} from 'react'
import { Alert } from '@mui/material'
import {
  fetchReleasePackage,
  type ReleasePackage,
} from '../../api/releasePackages'
import { toErrorMessage } from '../../lib/queryError'
import type { PackageHistoryEntry } from './PackageHistoryList'
import { isReleasePackageTerminal } from './releasePackageState'

type NavigationError = { id: number; error: unknown }
type DetailPatch = Partial<Pick<ReleasePackage, 'locked' | 'name'>>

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
}) {
  const [selectedDetail, setSelectedDetail] = useState<ReleasePackage | null>(
    null
  )
  const [loadingId, setLoadingId] = useState<number | null>(null)
  const [navigationError, setNavigationError] =
    useState<NavigationError | null>(null)
  const [refreshError, setRefreshError] = useState<unknown>(null)
  const openRequestRef = useRef(0)
  const openRef = useRef(open)
  const pendingRef = useRef(pending)
  useLayoutEffect(() => {
    openRef.current = open
    pendingRef.current = pending
    if (!open) openRequestRef.current += 1
  }, [open, pending])

  const cancelNavigation = useCallback(() => {
    openRequestRef.current += 1
    setSelectedId(null)
    setSelectedDetail(null)
    setLoadingId(null)
    setNavigationError(null)
    setRefreshError(null)
  }, [setSelectedId])
  const activeQueryRef = useRef(activeQuery)
  useLayoutEffect(() => {
    const queryChanged = activeQueryRef.current !== activeQuery
    activeQueryRef.current = activeQuery
    if (loadingId === null || (!queryChanged && !loadingMore)) return
    openRequestRef.current += 1
    const timer = window.setTimeout(cancelNavigation, 0)
    return () => window.clearTimeout(timer)
  }, [activeQuery, cancelNavigation, loadingId, loadingMore])

  const visibleDetail =
    selectedDetail?.id === selectedId ? selectedDetail : null
  useLayoutEffect(() => {
    if (open && selectedId !== null) focusDetail()
  }, [open, selectedId])

  const openPackage = useCallback(
    async (id: number) => {
      if (pendingRef.current) return
      const request = ++openRequestRef.current
      clearNotice()
      setNavigationError(null)
      setRefreshError(null)
      setLoadingId(null)
      const loaded = entries.find(
        (entry) => entry.detail?.kind === 'immutable' && entry.detail.id === id
      )?.detail
      if (loaded) {
        setSelectedDetail(null)
        setSelectedId(id)
        return
      }
      setSelectedId(null)
      setSelectedDetail(null)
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
        setSelectedDetail(detail)
        setLoadingId(null)
      } catch (error) {
        if (
          request !== openRequestRef.current ||
          !openRef.current ||
          pendingRef.current
        ) {
          return
        }
        setLoadingId(null)
        setNavigationError({ id, error })
      }
    },
    [clearNotice, entries, setSelectedId, workspaceId]
  )

  useEffect(() => {
    if (!open || !visibleDetail || isReleasePackageTerminal(visibleDetail)) {
      return
    }
    const request = openRequestRef.current
    const id = visibleDetail.id
    const timer = window.setInterval(async () => {
      try {
        const detail = await fetchReleasePackage(workspaceId, id)
        if (request === openRequestRef.current && openRef.current) {
          setSelectedDetail(detail)
          setRefreshError(null)
        }
      } catch (error) {
        if (request === openRequestRef.current && openRef.current) {
          setRefreshError(error)
        }
      }
    }, 2000)
    return () => window.clearInterval(timer)
  }, [open, visibleDetail, workspaceId])

  const updateSelectedDetail = useCallback((id: number, patch: DetailPatch) => {
    setSelectedDetail((current) =>
      current?.id === id ? { ...current, ...patch } : current
    )
  }, [])

  const shareEntries = visibleDetail
    ? [
        { summary: visibleDetail, detail: visibleDetail, error: null },
        ...entries.filter((entry) => entry.summary.id !== visibleDetail.id),
      ]
    : entries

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
        <Alert severity="warning">
          本次包详情刷新失败，当前显示上次有效快照：
          {toErrorMessage(refreshError)}
        </Alert>
      )}
    </>
  )

  return {
    selectedDetail: visibleDetail,
    navigationFeedback,
    shareEntries,
    openPackage,
    updateSelectedDetail,
  }
}
