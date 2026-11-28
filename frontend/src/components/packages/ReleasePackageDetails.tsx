import { useState } from 'react'
import { useQuery } from '@tanstack/react-query'
import { Alert, Button, Chip } from '@mui/material'
import {
  fetchAllReleasePackageItems,
  fetchAllReleasePackageJobs,
  releasePackageDownloadUrl,
  type ReleasePackage,
} from '../../api/releasePackages'
import { triggerDownload } from '../../lib/download'
import { formatBytes, formatRelativeTime } from '../../lib/formatters'
import { toErrorMessage } from '../../lib/queryError'
import { packageStatusLabel, shortHash } from './packagePresentation'
import {
  isReleasePackageJobFailed,
  isReleasePackageTerminal,
} from './releasePackageState'
import { ReleasePackageContents } from './ReleasePackageContents'
import styles from './ReleasePackages.module.css'

export function ReleasePackageDetails({
  workspaceId,
  package: pkg,
  onShare,
}: {
  workspaceId: string
  package: ReleasePackage
  onShare: () => void
}) {
  const [downloading, setDownloading] = useState(false)
  const [downloadError, setDownloadError] = useState<unknown>(null)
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
    refetchInterval: isReleasePackageTerminal(pkg) ? false : 2000,
  })
  const jobs = contentsQuery.data?.jobs ?? []
  const items = contentsQuery.data?.items ?? []
  const failedJobs = jobs.filter(isReleasePackageJobFailed)
  const canDownload = Boolean(
    pkg.download_url ||
    pkg.package_status === 'ready' ||
    pkg.package_status === 'ready_with_failures'
  )

  const download = async () => {
    if (downloading || !canDownload) return
    setDownloading(true)
    setDownloadError(null)
    try {
      await triggerDownload(
        pkg.download_url ?? releasePackageDownloadUrl(workspaceId, pkg.id),
        { fallbackToWindow: false }
      )
    } catch (error) {
      setDownloadError(error)
    } finally {
      setDownloading(false)
    }
  }

  return (
    <div className={styles.details}>
      <div className={styles.detailHeading}>
        <div>
          <div className={styles.titleLine}>
            <h3>发布包 #{pkg.id}</h3>
            <Chip size="small" label={packageStatusLabel(pkg.package_status)} />
            <Chip size="small" variant="outlined" label="不可变" />
          </div>
          <p className={styles.muted}>
            {pkg.name || '未命名'} · {formatRelativeTime(pkg.created_at)} ·{' '}
            {pkg.created_by || '未知创建者'}
          </p>
        </div>
        <div className={styles.detailActions}>
          <Button
            variant="outlined"
            onClick={() => void download()}
            disabled={!canDownload || downloading}
          >
            {downloading ? '正在准备下载…' : '下载'}
          </Button>
          <Button
            variant="contained"
            onClick={onShare}
            disabled={!pkg.shareable}
          >
            Share to Workspace
          </Button>
        </div>
      </div>

      {downloadError !== null && (
        <Alert
          severity="error"
          action={
            <Button color="inherit" onClick={() => void download()}>
              重试
            </Button>
          }
        >
          下载失败：{toErrorMessage(downloadError)}
        </Alert>
      )}
      <p className={styles.freezeNote}>
        来源 Jobs、Workflow revision 与 artifact hash 已在创建时冻结；源 Job
        后续重跑不会改变此包。
      </p>
      {pkg.error_message && <Alert severity="error">{pkg.error_message}</Alert>}

      <dl className={styles.summaryGrid}>
        <div>
          <dt>发布清单版本</dt>
          <dd>{pkg.release_manifest_revision ?? '—'}</dd>
        </div>
        <div>
          <dt>成功 / 失败 Jobs</dt>
          <dd>
            {pkg.succeeded_count ??
              jobs.filter((j) => j.status === 'succeeded').length}
            {' / '}
            {pkg.failed_count ?? failedJobs.length}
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
