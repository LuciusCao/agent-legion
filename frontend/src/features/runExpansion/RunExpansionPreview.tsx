import { useState } from 'react'
import { useQuery } from '@tanstack/react-query'
import { fetchRunExpansionItems } from '../../api/runExpansionApi'
import { toErrorMessage } from '../../lib/queryError'
import styles from './RunExpansionPreview.module.css'

const PAGE_SIZE = 3

export function RunExpansionPreview({
  workspaceId,
  runId,
}: {
  workspaceId: string
  runId: string
}) {
  const [cursors, setCursors] = useState<number[]>([0])
  const cursor = cursors[cursors.length - 1]
  const query = useQuery({
    queryKey: ['run-expansion-items', workspaceId, runId, cursor, PAGE_SIZE],
    queryFn: () =>
      fetchRunExpansionItems(workspaceId, runId, {
        cursor,
        limit: PAGE_SIZE,
      }),
  })
  const data = query.data

  return (
    <section className={styles.preview} aria-label="条目预览">
      <div className={styles.heading}>
        <span>条目预览</span>
        <span>
          {data
            ? `共 ${data.total.toLocaleString()} 条 · 确认后创建任务`
            : '正在读取'}
        </span>
      </div>
      {data?.planning_content_hash && (
        <div className={styles.hash} title={data.planning_content_hash}>
          准备内容 Hash {data.planning_content_hash.slice(0, 12)}…
        </div>
      )}
      {query.isLoading && <p className={styles.status}>正在加载条目…</p>}
      {query.error && (
        <div>
          <p className={styles.error} role="alert">
            条目读取失败：{toErrorMessage(query.error)}
          </p>
          <button
            type="button"
            className={styles.pagerButton}
            onClick={() => void query.refetch()}
          >
            重试
          </button>
        </div>
      )}
      <div className={styles.items}>
        {data?.items.map((item) => (
          <article className={styles.item} key={item.position}>
            <div className={styles.itemMeta}>
              <span className={styles.position}>#{item.position + 1}</span>
              <span className={styles.title}>{item.title}</span>
            </div>
            <div className={styles.sourceJob} title={item.source_job_id}>
              来源 Job {item.source_job_id}
            </div>
            <pre className={styles.params}>
              {Object.keys(item.params).length > 0
                ? JSON.stringify(item.params, null, 2)
                : '无参数'}
            </pre>
          </article>
        ))}
      </div>
      <div className={styles.pager}>
        <button
          type="button"
          className={styles.pagerButton}
          disabled={cursors.length === 1 || query.isFetching}
          onClick={() => setCursors((current) => current.slice(0, -1))}
        >
          上一页
        </button>
        <button
          type="button"
          className={styles.pagerButton}
          disabled={data?.next_cursor == null || query.isFetching}
          onClick={() =>
            setCursors((current) =>
              data?.next_cursor == null
                ? current
                : [...current, data.next_cursor]
            )
          }
        >
          下一页
        </button>
      </div>
    </section>
  )
}
