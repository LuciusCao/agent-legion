import type {
  ReleasePackage,
  ReleasePackageJob,
} from '../../api/releasePackages'
import { isReleasePackageJobFailed } from './releasePackageState'

export function releasePackageJobCounts(
  pkg: ReleasePackage,
  jobs: ReleasePackageJob[],
  contentsLoaded: boolean
): { succeeded: number | null; failed: number | null } {
  if (
    pkg.package_status === 'ready' ||
    pkg.package_status === 'ready_with_failures'
  ) {
    return {
      succeeded: pkg.succeeded_count ?? null,
      failed: pkg.failed_count ?? null,
    }
  }
  if (!contentsLoaded) return { succeeded: null, failed: null }
  return {
    succeeded: jobs.filter((job) => job.status === 'succeeded').length,
    failed: jobs.filter(isReleasePackageJobFailed).length,
  }
}
