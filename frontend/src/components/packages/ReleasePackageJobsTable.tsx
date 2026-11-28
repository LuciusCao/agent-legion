import type { ReleasePackageJob } from '../../api/releasePackages'
import { shortHash } from './packagePresentation'
import { isReleasePackageJobPending } from './releasePackageState'
import styles from './ReleasePackages.module.css'

export function ReleasePackageJobsTable({
  jobs,
}: {
  jobs: ReleasePackageJob[]
}) {
  return (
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
                    {isReleasePackageJobPending(job)
                      ? '创建中'
                      : job.status === 'succeeded'
                        ? '成功'
                        : '失败'}
                  </strong>
                  {(job.reason_code || job.message) && (
                    <span
                      className={
                        isReleasePackageJobPending(job)
                          ? styles.muted
                          : styles.failureText
                      }
                    >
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
        {jobs.length === 0 && <p className={styles.empty}>没有来源 Job 记录</p>}
      </div>
    </section>
  )
}
