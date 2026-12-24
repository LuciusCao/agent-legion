import {
  useCallback,
  useEffect,
  useLayoutEffect,
  useRef,
  useState,
} from 'react'
import { fetchWorkspacePackages } from '../../api'
import { fetchReleasePackage } from '../../api/releasePackages'
import type { WorkspacePackagesQuery } from '../../types/packageTypes'
import type { PackageHistoryEntry } from './PackageHistoryList'

export function usePackageHistoryEntriesQuery(workspaceId: string) {
  const [entries, setEntries] = useState<PackageHistoryEntry[]>([])
  const [refreshing, setRefreshing] = useState(false)
  const [loadError, setLoadError] = useState<unknown>(null)
  const [queryInput, setQueryInput] = useState('')
  const [query, setQuery] = useState('')
  const [nextCursor, setNextCursor] = useState<string | null>(null)
  const [loadingMore, setLoadingMore] = useState(false)
  const [loadMoreError, setLoadMoreError] = useState<unknown>(null)
  const requestId = useRef(0)
  const loadingRef = useRef(false)
  const entriesRef = useRef<PackageHistoryEntry[]>([])
  const cursorRef = useRef<string | null>(null)
  const queryInputRef = useRef(queryInput)
  useLayoutEffect(() => {
    entriesRef.current = entries
    cursorRef.current = nextCursor
    queryInputRef.current = queryInput
  }, [entries, nextCursor, queryInput])

  useEffect(() => {
    const timer = window.setTimeout(() => setQuery(queryInput.trim()), 250)
    return () => window.clearTimeout(timer)
  }, [queryInput])

  const fetchPage = useCallback(
    async (options?: WorkspacePackagesQuery) => {
      const data = options
        ? await fetchWorkspacePackages(workspaceId, options)
        : await fetchWorkspacePackages(workspaceId)
      const details = await Promise.allSettled(
        data.packages.map((pkg) => fetchReleasePackage(workspaceId, pkg.id))
      )
      const previousById = new Map(
        entriesRef.current.map((entry) => [entry.summary.id, entry.detail])
      )
      return {
        nextCursor: data.next_cursor ?? null,
        entries: data.packages.map((summary, index) => {
          const detail = details[index]
          return {
            summary,
            detail:
              detail.status === 'fulfilled'
                ? detail.value
                : (previousById.get(summary.id) ?? null),
            error: detail.status === 'rejected' ? detail.reason : null,
          }
        }),
      }
    },
    [workspaceId]
  )

  const load = useCallback(
    async (
      force = false,
      queryOverride?: string
    ): Promise<PackageHistoryEntry[] | null> => {
      if (loadingRef.current && !force) return null
      const requestedQuery = queryOverride ?? query
      if (
        queryOverride !== undefined &&
        (queryOverride !== query || queryOverride !== queryInputRef.current)
      ) {
        setQueryInput(queryOverride)
        setQuery(queryOverride)
      }
      loadingRef.current = true
      const request = ++requestId.current
      setRefreshing(true)
      setLoadingMore(false)
      setLoadMoreError(null)
      setLoadError(null)
      try {
        const page = await fetchPage(
          requestedQuery ? { q: requestedQuery, limit: 20 } : undefined
        )
        if (request !== requestId.current) {
          return queryOverride === undefined ? null : page.entries
        }
        setEntries(page.entries)
        setNextCursor(page.nextCursor)
        return page.entries
      } catch (error) {
        if (request === requestId.current) setLoadError(error)
        return null
      } finally {
        if (request === requestId.current) {
          loadingRef.current = false
          setRefreshing(false)
        }
      }
    },
    [fetchPage, query]
  )

  const loadMore = useCallback(async () => {
    const cursor = cursorRef.current
    if (!cursor || loadingRef.current) return
    loadingRef.current = true
    const request = ++requestId.current
    setLoadingMore(true)
    setLoadMoreError(null)
    try {
      const page = await fetchPage({
        cursor,
        ...(query ? { q: query, limit: 20 } : {}),
      })
      if (request !== requestId.current) return
      setEntries((current) => {
        const ids = new Set(current.map((entry) => entry.summary.id))
        return [
          ...current,
          ...page.entries.filter((entry) => !ids.has(entry.summary.id)),
        ]
      })
      setNextCursor(page.nextCursor)
    } catch (error) {
      if (request === requestId.current) setLoadMoreError(error)
    } finally {
      if (request === requestId.current) {
        loadingRef.current = false
        setLoadingMore(false)
      }
    }
  }, [fetchPage, query])

  return {
    entries,
    setEntries,
    refreshing,
    loadError,
    load,
    search: {
      query: queryInput,
      setQuery: setQueryInput,
      activeQuery: query,
      nextCursor,
      loadingMore,
      loadMoreError,
      loadMore,
    },
  }
}
