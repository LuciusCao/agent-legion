import type { WorkspacePackagesQuery } from '../../types/packageTypes'
import type { PackageHistoryEntry } from './PackageHistoryList'
import type { PackageHistoryPage } from './packageHistoryPages'

type PackageSummary = PackageHistoryEntry['summary']
type FetchPage = (
  options?: WorkspacePackagesQuery
) => Promise<PackageHistoryPage>

function coversBoundary(
  page: PackageHistoryPage,
  boundary: PackageSummary | null
) {
  if (!boundary) return true
  const oldest = page.entries[page.entries.length - 1]?.summary
  if (!oldest) return false
  const timestampDelta =
    Date.parse(oldest.created_at) - Date.parse(boundary.created_at)
  return (
    timestampDelta < 0 || (timestampDelta === 0 && oldest.id <= boundary.id)
  )
}

export async function fetchPackageHistoryPages(
  requestedQuery: string,
  previousEntries: PackageHistoryEntry[] | null,
  fetchPage: FetchPage
): Promise<PackageHistoryPage[]> {
  const boundary = previousEntries
    ? (previousEntries[previousEntries.length - 1]?.summary ?? null)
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
