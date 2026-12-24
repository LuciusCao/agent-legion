import {
  useCallback,
  useEffect,
  useLayoutEffect,
  useRef,
  useState,
} from 'react'
import type { WorkspacePackagesQuery } from '../../types/packageTypes'
import type { PackageHistoryEntry } from './PackageHistoryList'
import {
  fetchPackageHistoryPage,
  mergePackageHistoryPages,
} from './packageHistoryPages'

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
  const pageCursorsRef = useRef<Array<string | null>>([null])
  const loadedQueryRef = useRef('')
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
    (options?: WorkspacePackagesQuery) =>
      fetchPackageHistoryPage(workspaceId, options, entriesRef),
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
        const cursors =
          loadedQueryRef.current === requestedQuery
            ? pageCursorsRef.current
            : [null]
        const pages = []
        for (const cursor of cursors) {
          const options = {
            ...(requestedQuery ? { q: requestedQuery, limit: 20 } : {}),
            ...(cursor ? { cursor } : {}),
          }
          pages.push(
            await fetchPage(
              Object.keys(options).length > 0 ? options : undefined
            )
          )
        }
        const { entries: nextEntries, cursors: nextCursors } =
          mergePackageHistoryPages(pages)
        if (request !== requestId.current) {
          return queryOverride === undefined ? null : nextEntries
        }
        loadedQueryRef.current = requestedQuery
        pageCursorsRef.current = nextCursors
        setEntries(nextEntries)
        setNextCursor(pages[pages.length - 1].nextCursor)
        return nextEntries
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
      loadedQueryRef.current = query
      if (
        pageCursorsRef.current[pageCursorsRef.current.length - 1] !== cursor
      ) {
        pageCursorsRef.current.push(cursor)
      }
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
