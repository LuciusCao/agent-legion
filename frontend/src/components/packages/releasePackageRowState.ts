import type {
  ReleasePackage,
  ReleasePackageItem,
  ReleasePackageJob,
} from '../../api/releasePackages'
import {
  isReleasePackageItemPending,
  isReleasePackageJobPending,
  isReleasePackageStoppedStatus,
} from './releasePackageState'

export function releasePackageJobState(
  job: ReleasePackageJob,
  packageStatus: ReleasePackage['package_status']
): 'unprocessed' | 'pending' | 'succeeded' | 'failed' {
  if (isReleasePackageJobPending(job)) {
    return isReleasePackageStoppedStatus(packageStatus)
      ? 'unprocessed'
      : 'pending'
  }
  return job.status === 'succeeded' ? 'succeeded' : 'failed'
}

export function releasePackageItemState(
  item: ReleasePackageItem,
  packageStatus: ReleasePackage['package_status']
): 'unprocessed' | 'pending' | 'ready' | 'failed' {
  if (isReleasePackageItemPending(item)) {
    return isReleasePackageStoppedStatus(packageStatus)
      ? 'unprocessed'
      : 'pending'
  }
  return item.status === 'ready' ? 'ready' : 'failed'
}
