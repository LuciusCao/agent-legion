import { useQuery } from '@tanstack/react-query'
import { fetchJobInputSources } from '../../api/runExpansionApi'
import { MaterialIcon } from '../../components/MaterialIcon'
import { toErrorMessage } from '../../lib/queryError'
import styles from './JobInputSourcesPanel.module.css'

export function JobInputSourcesPanel({
  workspaceId,
  jobId,
}: {
  workspaceId: string
  jobId: string
}) {
  const query = useQuery({
    queryKey: ['job-input-sources', workspaceId, jobId],
    queryFn: () => fetchJobInputSources(workspaceId, jobId),
  })
  const data = query.data
  const sources = data?.sources ?? []
  const hasParams = Object.keys(data?.params ?? {}).length > 0
  if (query.error) {
    return (
      <section className={styles.panel} aria-label="输入与来源">
        <p className={styles.error} role="alert">
          输入来源加载失败：{toErrorMessage(query.error)}
        </p>
      </section>
    )
  }
  if (!data || (!hasParams && sources.length === 0)) return null

  return (
    <section className={styles.panel} aria-label="输入与来源">
      <div className={styles.header}>
        <MaterialIcon name="account_tree" sx={{ fontSize: 20 }} />
        <h2 className={styles.title}>输入与来源</h2>
        {data.item_index != null && (
          <span className={styles.itemIndex}>条目 #{data.item_index + 1}</span>
        )}
      </div>
      {hasParams && (
        <div className={styles.paramsBlock}>
          <span className={styles.label}>参数</span>
          <pre className={styles.params}>
            {JSON.stringify(data.params, null, 2)}
          </pre>
        </div>
      )}
      <div className={styles.sources}>
        {sources.map((source) => {
          const hashMatch =
            source.source_content_hash === source.target_content_hash
          return (
            <article
              className={styles.source}
              key={source.source_package_item_id}
            >
              <dl className={styles.sourceGrid}>
                <dt>来源 Workspace</dt>
                <dd>{source.source_workspace_id}</dd>
                <dt>发布包 / 来源 Job</dt>
                <dd>
                  #{source.source_package_id} / {source.source_job_id}
                </dd>
                <dt>来源产物</dt>
                <dd>
                  {source.source_node_key} / {source.source_artifact_name} ·
                  版本 {source.source_artifact_version}
                </dd>
                <dt>Workflow revision</dt>
                <dd>{source.source_workflow_revision_id}</dd>
                <dt>内容 SHA-256</dt>
                <dd>{source.source_content_hash}</dd>
              </dl>
              <span
                className={`${styles.hashMatch} ${hashMatch ? '' : styles.hashMismatch}`}
              >
                <MaterialIcon
                  name={hashMatch ? 'check_circle' : 'error'}
                  sx={{ fontSize: 17 }}
                />
                {hashMatch ? '接收字节与来源一致' : '接收字节与来源不一致'}
              </span>
            </article>
          )
        })}
      </div>
    </section>
  )
}
