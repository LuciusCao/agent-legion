import type {
  ReleasePackage,
  ReleasePackageItem,
  ReleasePackageJob,
} from '../../api/releasePackages'

const TERMINAL_PACKAGE_STATUSES = new Set([
  'ready',
  'ready_with_failures',
  'failed',
  'cancelled',
])

export function isReleasePackageTerminalStatus(
  status: ReleasePackage['package_status']
) {
  return TERMINAL_PACKAGE_STATUSES.has(status ?? '')
}

export function isReleasePackageStoppedStatus(
  status: ReleasePackage['package_status']
) {
  return status === 'failed' || status === 'cancelled'
}

export function isReleasePackageTerminal(pkg: ReleasePackage) {
  return isReleasePackageTerminalStatus(pkg.package_status)
}

export function isReleasePackageJobPending(job: ReleasePackageJob) {
  return (
    job.reason_code === 'build_in_progress' ||
    (job.status !== 'succeeded' && job.status !== 'failed')
  )
}

export function isReleasePackageJobFailed(job: ReleasePackageJob) {
  return job.status === 'failed' && !isReleasePackageJobPending(job)
}

export function isReleasePackageItemPending(item: ReleasePackageItem) {
  return (
    item.status === 'pending' ||
    item.status === 'building' ||
    item.reason_code === 'build_in_progress'
  )
}

export function isReleasePackageItemFailed(item: ReleasePackageItem) {
  return item.status !== 'ready' && !isReleasePackageItemPending(item)
}
