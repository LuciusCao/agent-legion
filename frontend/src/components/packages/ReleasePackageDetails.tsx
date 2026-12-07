import { useQuery } from '@tanstack/react-query'
import { Alert, Button, Chip } from '@mui/material'
import {
  fetchAllReleasePackageItems,
  fetchAllReleasePackageJobs,
  type ReleasePackage,
} from '../../api/releasePackages'
import { formatBytes, formatRelativeTime } from '../../lib/formatters'
import { toErrorMessage } from '../../lib/queryError'
import { packageStatusLabel, shortHash } from './packagePresentation'
import {
  isReleasePackageJobFailed,
  isReleasePackageTerminal,
} from './releasePackageState'
import { releasePackageJobCounts } from './releasePackageCounts'
import type {
  ReleasePackagePendingAction,
  ReleasePackageRetryableAction,
} from './releasePackageLifecycle'
import { ReleasePackageDetailActions } from './ReleasePackageDetailActions'
import { ReleasePackageContents } from './ReleasePackageContents'
import styles from './ReleasePackages.module.css'
import lifecycleStyles from './ReleasePackageLifecycle.module.css'

export function ReleasePackageDetails({
  workspaceId,
  package: pkg,
  canEdit,
  pending,
  onShare,
  onAction,
  onDelete,
}: {
  workspaceId: string
  package: ReleasePackage
  canEdit: boolean
  pending: ReleasePackagePendingAction | null
  onShare: () => void
  onAction: (action: ReleasePackageRetryableAction) => void
  onDelete: () => void
}) {
  const contentsQuery = useQuery({
    queryKey: [
      'release-package-contents',
      workspaceId,
      pkg.id,
      pkg.status,
      pkg.package_status,
      pkg.updated_at,
      pkg.finished_at,
      pkg.package_manifest_hash,
    ],
    queryFn: async ({ signal }) => {
      const [jobs, items] = await Promise.all([
        fetchAllReleasePackageJobs(workspaceId, pkg.id, signal),
        fetchAllReleasePackageItems(workspaceId, pkg.id, signal),
      ])
      return { jobs, items }
    },
    refetchInterval:
      isReleasePackageTerminal(pkg) || pending !== null ? false : 2000,
  })
  const jobs = contentsQuery.data?.jobs ?? []
  const items = contentsQuery.data?.items ?? []
  const jobCounts = releasePackageJobCounts(
    pkg,
    jobs,
    Boolean(contentsQuery.data && !contentsQuery.error)
  )
  const hasFailedJobs = Boolean(
    contentsQuery.data &&
    !contentsQuery.error &&
    jobs.some(isReleasePackageJobFailed)
  )

  return (
    <div className={styles.details}>
      <div className={styles.detailHeading}>
        <div>
          <div className={styles.titleLine}>
            <h3 id="release-package-detail-heading" tabIndex={-1}>
              发布包 #{pkg.id}
            </h3>
            <Chip size="small" label={packageStatusLabel(pkg.package_status)} />
            <Chip size="small" variant="outlined" label="不可变" />
            {Boolean(pkg.locked) && <Chip size="small" label="已锁定" />}
          </div>
          <p className={styles.muted}>
            {pkg.name || '未命名'} · {formatRelativeTime(pkg.created_at)} ·{' '}
            {pkg.created_by || '未知创建者'}
            {pkg.retry_of_package_id
              ? ` · 重试自 #${pkg.retry_of_package_id}`
              : ''}
          </p>
        </div>
        <ReleasePackageDetailActions
          package={pkg}
          canEdit={canEdit}
          hasFailedJobs={hasFailedJobs}
          pending={pending}
          onShare={onShare}
          onAction={onAction}
          onDelete={onDelete}
        />
      </div>

      <p className={styles.freezeNote}>
        来源 Jobs、Workflow revision 与 artifact hash 已在创建时冻结；源 Job
        后续重跑不会改变此包。
      </p>
      {Boolean(pkg.locked) && (
        <p className={`${styles.freezeNote} ${lifecycleStyles.lockNote}`}>
          此包已锁定。锁定只阻止删除；查看、下载、Share 与重试失败 Jobs
          均不受影响。
        </p>
      )}
      {pkg.error_message && <Alert severity="error">{pkg.error_message}</Alert>}

      <dl className={styles.summaryGrid}>
        <div>
          <dt>发布清单版本</dt>
          <dd>{pkg.release_manifest_revision ?? '—'}</dd>
        </div>
        <div>
          <dt>成功 / 失败 Jobs</dt>
          <dd>
            {jobCounts.succeeded ?? '—'} / {jobCounts.failed ?? '—'}
          </dd>
        </div>
        <div>
          <dt>包大小</dt>
          <dd>{formatBytes(pkg.size_bytes)}</dd>
        </div>
        <div className={styles.hashCell}>
          <dt>发布清单 Hash</dt>
          <dd>
            <code title={pkg.release_manifest_hash ?? undefined}>
              {shortHash(pkg.release_manifest_hash)}
            </code>
          </dd>
        </div>
        <div className={styles.hashCell}>
          <dt>发布包 Hash</dt>
          <dd>
            <code title={pkg.package_manifest_hash ?? undefined}>
              {shortHash(pkg.package_manifest_hash)}
            </code>
          </dd>
        </div>
      </dl>

      {contentsQuery.isLoading ? (
        <p role="status" className={styles.status}>
          正在加载来源 Jobs 与包详情…
        </p>
      ) : contentsQuery.error ? (
        <Alert
          severity="error"
          action={
            <Button
              color="inherit"
              onClick={() => void contentsQuery.refetch()}
            >
              重试
            </Button>
          }
        >
          包详情加载失败：{toErrorMessage(contentsQuery.error)}
        </Alert>
      ) : (
        <ReleasePackageContents
          jobs={jobs}
          items={items}
          packageStatus={pkg.package_status}
        />
      )}
    </div>
  )
}
