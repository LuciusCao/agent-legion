import type {
  ReleasePackage,
  ReleasePackageJob,
} from '../../api/releasePackages'
import { shortHash } from './packagePresentation'
import { releasePackageJobState } from './releasePackageRowState'
import { ReleasePackageRowStatus } from './ReleasePackageRowStatus'
import styles from './ReleasePackages.module.css'

export function ReleasePackageJobsTable({
  jobs,
  packageStatus,
}: {
  jobs: ReleasePackageJob[]
  packageStatus: ReleasePackage['package_status']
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
            {jobs.map((job) => {
              const state = releasePackageJobState(job, packageStatus)
              return (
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
                    <ReleasePackageRowStatus
                      state={state}
                      reasonCode={job.reason_code}
                      message={job.message}
                    />
                  </td>
                </tr>
              )
            })}
          </tbody>
        </table>
        {jobs.length === 0 && <p className={styles.empty}>没有来源 Job 记录</p>}
      </div>
    </section>
  )
}
