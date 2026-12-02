import { Alert } from '@mui/material'
import type {
  ReleasePackage,
  ReleasePackageItem,
  ReleasePackageJob,
} from '../../api/releasePackages'
import { shortHash } from './packagePresentation'
import {
  isReleasePackageItemFailed,
  isReleasePackageJobFailed,
} from './releasePackageState'
import {
  releasePackageItemState,
  releasePackageJobState,
} from './releasePackageRowState'
import { ReleasePackageJobsTable } from './ReleasePackageJobsTable'
import { ReleasePackageRowStatus } from './ReleasePackageRowStatus'
import styles from './ReleasePackages.module.css'

export function ReleasePackageContents({
  jobs,
  items,
  packageStatus,
}: {
  jobs: ReleasePackageJob[]
  items: ReleasePackageItem[]
  packageStatus: ReleasePackage['package_status']
}) {
  const failedJobs = jobs.filter(isReleasePackageJobFailed)
  const pendingJobs = jobs.filter(
    (job) => releasePackageJobState(job, packageStatus) === 'pending'
  )
  const unprocessedJobs = jobs.filter(
    (job) => releasePackageJobState(job, packageStatus) === 'unprocessed'
  )
  const failedItems = items.filter(isReleasePackageItemFailed)
  return (
    <>
      {failedJobs.length > 0 && (
        <Alert severity="warning">
          {failedJobs.length} 个来源 Job 未能完整打包；其他可用项仍保持冻结。
        </Alert>
      )}
      {pendingJobs.length > 0 && (
        <Alert severity="info">
          {pendingJobs.length} 个来源 Job 仍在创建，当前状态不是最终失败。
        </Alert>
      )}
      {unprocessedJobs.length > 0 && (
        <Alert severity="info">
          {unprocessedJobs.length} 个来源 Job 未执行，已随包终止；这不代表这些
          Job 自身失败。
        </Alert>
      )}
      <ReleasePackageJobsTable jobs={jobs} packageStatus={packageStatus} />

      <section>
        <h4>包内 Artifacts</h4>
        <p className={styles.muted}>只读快照，不提供重新挑选或替换。</p>
        <div className={styles.tableWrap}>
          <table className={styles.table}>
            <thead>
              <tr>
                <th>Artifact</th>
                <th>来源</th>
                <th>版本 / Hash</th>
                <th>状态</th>
              </tr>
            </thead>
            <tbody>
              {items.map((item) => {
                const state = releasePackageItemState(item, packageStatus)
                return (
                  <tr key={item.id}>
                    <td data-label="Artifact">{item.artifact_name}</td>
                    <td data-label="来源">
                      {item.job_id} / {item.node_key}
                    </td>
                    <td data-label="版本 / Hash">
                      <div>{item.artifact_version}</div>
                      <code title={item.content_hash}>
                        {shortHash(item.content_hash)}
                      </code>
                    </td>
                    <td data-label="状态">
                      <ReleasePackageRowStatus
                        state={state}
                        reasonCode={item.reason_code}
                        message={item.message}
                      />
                    </td>
                  </tr>
                )
              })}
            </tbody>
          </table>
          {items.length === 0 && (
            <p className={styles.empty}>
              零发布输出；来源 Jobs 与版本仍已冻结。
            </p>
          )}
        </div>
        {failedItems.length > 0 && (
          <p className={styles.failureText}>
            {failedItems.length} 个 artifact 未写入发布包。
          </p>
        )}
      </section>
    </>
  )
}
