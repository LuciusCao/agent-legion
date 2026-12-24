import type { ReleasePackage } from '../../api/releasePackages'
import type { WorkspacePackageItem } from '../../types/packageTypes'

export type PackageHistoryEntry = {
  summary: WorkspacePackageItem
  detail: ReleasePackage | null
  error: unknown | null
}
