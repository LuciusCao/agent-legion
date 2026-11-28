import { Alert } from '@mui/material'
import type {
  ReleasePackageItem,
  ReleasePackageJob,
} from '../../api/releasePackages'
import { shortHash } from './packagePresentation'
import styles from './ReleasePackages.module.css'

export function ReleasePackageContents({
  jobs,
  items,
}: {
  jobs: ReleasePackageJob[]
  items: ReleasePackageItem[]
}) {
  const failedJobs = jobs.filter((job) => job.status === 'failed')
  const failedItems = items.filter((item) => item.status !== 'ready')
  return (
    <>
      {failedJobs.length > 0 && (
        <Alert severity="warning">
          {failedJobs.length} 个来源 Job 未能完整打包；其他可用项仍保持冻结。
        </Alert>
      )}
      <section>
        <h4>来源 Job 快照</h4>
        <div className={styles.tableWrap}>
          <table className={styles.table}>
            <thead>
              <tr>
                <th>Job</th>
                <th>Workflow revision</th>
                <th>Workflow Hash</th>
                <th>状态与失败原因</th>
              </tr>
            </thead>
            <tbody>
              {jobs.map((job) => (
                <tr key={`${job.seq}-${job.job_id}`}>
                  <td data-label="Job">{job.job_id}</td>
                  <td data-label="Workflow revision">
                    {job.workflow_revision_id}
                  </td>
                  <td data-label="Workflow Hash">
                    <code title={job.workflow_definition_hash}>
                      {shortHash(job.workflow_definition_hash)}
                    </code>
                  </td>
                  <td data-label="状态与失败原因">
                    <strong>
                      {job.status === 'succeeded' ? '成功' : '失败'}
                    </strong>
                    {(job.reason_code || job.message) && (
                      <span className={styles.failureText}>
                        {[job.reason_code, job.message]
                          .filter(Boolean)
                          .join(' · ')}
                      </span>
                    )}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
          {jobs.length === 0 && (
            <p className={styles.empty}>没有来源 Job 记录</p>
          )}
        </div>
      </section>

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
              {items.map((item) => (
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
                    <strong>
                      {item.status === 'ready' ? '已冻结' : '失败'}
                    </strong>
                    {item.status !== 'ready' && (
                      <span className={styles.failureText}>
                        {[item.reason_code, item.message]
                          .filter(Boolean)
                          .join(' · ')}
                      </span>
                    )}
                  </td>
                </tr>
              ))}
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
