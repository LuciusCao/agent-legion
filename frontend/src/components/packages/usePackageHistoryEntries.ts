import { useCallback, useLayoutEffect, useRef, useState } from 'react'
import { fetchWorkspacePackages } from '../../api'
import { fetchReleasePackage } from '../../api/releasePackages'
import type { PackageHistoryEntry } from './PackageHistoryList'

export function usePackageHistoryEntries(workspaceId: string) {
  const [entries, setEntries] = useState<PackageHistoryEntry[]>([])
  const [refreshing, setRefreshing] = useState(false)
  const [loadError, setLoadError] = useState<unknown>(null)
  const requestId = useRef(0)
  const loadingRef = useRef(false)
  const entriesRef = useRef<PackageHistoryEntry[]>([])
  useLayoutEffect(() => {
    entriesRef.current = entries
  }, [entries])

  const load = useCallback(
    async (force = false): Promise<PackageHistoryEntry[] | null> => {
      if (loadingRef.current && !force) return null
      loadingRef.current = true
      const request = ++requestId.current
      setRefreshing(true)
      setLoadError(null)
      try {
        const data = await fetchWorkspacePackages(workspaceId)
        const details = await Promise.allSettled(
          data.packages.map((pkg) => fetchReleasePackage(workspaceId, pkg.id))
        )
        if (request !== requestId.current) return null
        const previousById = new Map(
          entriesRef.current.map((entry) => [entry.summary.id, entry.detail])
        )
        const nextEntries = data.packages.map((summary, index) => {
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
        setEntries(nextEntries)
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
    [workspaceId]
  )

  return { entries, setEntries, refreshing, loadError, load }
}
