import type { ReleasePackage } from '../../api/releasePackages'

export type PackageOpenOrigin = 'list' | 'receipt'

export type ReleasePackageLifecycleAction =
  | 'lock'
  | 'unlock'
  | 'delete'
  | 'download'
  | 'retry'

export type ReleasePackageRetryableAction = Exclude<
  ReleasePackageLifecycleAction,
  'delete'
>

export type ReleasePackagePendingAction = {
  action: ReleasePackageLifecycleAction
  packageId: number
}

export type ReleasePackageRetryablePendingAction = {
  action: ReleasePackageRetryableAction
  packageId: number
}

export type ReleasePackageNotice = {
  severity: 'success' | 'warning' | 'error'
  message: string
  retry: ReleasePackageRetryablePendingAction | null
}

export const releasePackageActionLabels: Record<
  ReleasePackageLifecycleAction,
  string
> = {
  lock: '锁定',
  unlock: '解锁',
  delete: '删除',
  download: '下载',
  retry: '重试失败 Jobs',
}

export function canDownloadReleasePackage(pkg: ReleasePackage) {
  return Boolean(
    pkg.download_url ||
    pkg.package_status === 'ready' ||
    pkg.package_status === 'ready_with_failures'
  )
}

export function isLockedDeleteError(error: unknown) {
  if (typeof error !== 'object' || error === null || !('status' in error)) {
    return false
  }
  return (
    (error as { status?: unknown }).status === 400 &&
    error instanceof Error &&
    /locked|锁定/i.test(error.message)
  )
}

export function releasePackageActionId(
  origin: PackageOpenOrigin | 'detail',
  action: ReleasePackageLifecycleAction | 'open' | 'share' | 'rename',
  packageId: number
) {
  return `release-package-${origin}-${action}-${packageId}`
}
