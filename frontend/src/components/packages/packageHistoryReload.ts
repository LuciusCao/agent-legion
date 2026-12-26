import type { WorkspacePackagesQuery } from '../../types/packageTypes'
import type { PackageHistoryEntry } from './PackageHistoryList'
import type { PackageHistoryPage } from './packageHistoryPages'
import {
  comparePackageHistoryPositions,
  parsePackageHistoryPosition,
  type PackageHistoryPosition,
} from './packageHistoryTimestamp'

type FetchPage = (
  options?: WorkspacePackagesQuery
) => Promise<PackageHistoryPage>

function coversBoundary(
  page: PackageHistoryPage,
  boundary: PackageHistoryPosition | null
) {
  if (!boundary) return true
  const oldest = page.entries[page.entries.length - 1]?.summary
  if (!oldest) return false
  return (
    comparePackageHistoryPositions(
      parsePackageHistoryPosition(oldest),
      boundary
    ) <= 0
  )
}

export async function fetchPackageHistoryPages(
  requestedQuery: string,
  previousEntries: PackageHistoryEntry[] | null,
  fetchPage: FetchPage
): Promise<PackageHistoryPage[]> {
  const boundarySummary = previousEntries
    ? (previousEntries[previousEntries.length - 1]?.summary ?? null)
    : null
  const boundary = boundarySummary
    ? parsePackageHistoryPosition(boundarySummary)
    : null
  const pages: PackageHistoryPage[] = []
  const seenCursors = new Set<string>()
  let cursor: string | null = null
  while (true) {
    const options = {
      ...(requestedQuery ? { q: requestedQuery, limit: 20 } : {}),
      ...(cursor ? { cursor } : {}),
    }
    const page = await fetchPage(
      Object.keys(options).length > 0 ? options : undefined
    )
    pages.push(page)
    if (page.entries.length === 0 && page.nextCursor !== null) {
      throw new Error('Package history cursor made no progress')
    }
    if (coversBoundary(page, boundary) || page.nextCursor === null) {
      return pages
    }
    if (seenCursors.has(page.nextCursor)) {
      throw new Error('Package history cursor did not advance')
    }
    seenCursors.add(page.nextCursor)
    cursor = page.nextCursor
  }
}
