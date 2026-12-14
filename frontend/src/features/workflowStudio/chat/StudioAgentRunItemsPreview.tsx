import { useEffect, useState } from 'react'
import { useQuery } from '@tanstack/react-query'
import { fetchStudioExpansionItems } from '../../../api/studioAgentWorkspace'
import { toErrorMessage } from '../../../lib/queryError'
import styles from './StudioAgentRunItemsPreview.module.css'

const PAGE_SIZE = 3

export function StudioAgentRunItemsPreview({
  homeWorkspaceId,
  targetWorkspaceId,
  runId,
  expectedTotal,
  expectedPlanningHash,
  required,
  onValidationChange,
}: {
  homeWorkspaceId: string
  targetWorkspaceId: string
  runId: string
  expectedTotal: number | null
  expectedPlanningHash: string | null
  required: boolean
  onValidationChange: (valid: boolean) => void
}) {
  const [cursors, setCursors] = useState<number[]>([0])
  const cursor = cursors[cursors.length - 1]
  const query = useQuery({
    queryKey: [
      'studio-agent-run-items',
      homeWorkspaceId,
      targetWorkspaceId,
      runId,
      cursor,
    ],
    queryFn: ({ signal }) =>
      fetchStudioExpansionItems(homeWorkspaceId, targetWorkspaceId, runId, {
        cursor,
        limit: PAGE_SIZE,
        signal,
      }),
    refetchOnWindowFocus: false,
  })
  const totalMatches =
    expectedTotal === null || query.data?.total === expectedTotal
  const hashMatches =
    expectedPlanningHash === null ||
    query.data?.planning_content_hash === expectedPlanningHash
  const valid = Boolean(
    query.data && totalMatches && hashMatches && !query.isError
  )
  useEffect(() => {
    onValidationChange(required ? valid : true)
  }, [onValidationChange, required, valid])

  return (
    <section className={styles.preview} aria-label="条目预览">
      <div className={styles.heading}>
        <strong>条目预览</strong>
        <span>
          {query.data
            ? `共 ${query.data.total} 条 · 翻页不会更改本次确认的内容`
            : '正在读取本次确认的条目'}
        </span>
      </div>
      {query.isLoading && <p className={styles.status}>正在加载条目…</p>}
      {query.error && (
        <div className={styles.error} role="alert">
          <p>条目读取失败：{toErrorMessage(query.error)}</p>
          <button type="button" onClick={() => void query.refetch()}>
            重试
          </button>
        </div>
      )}
      {query.data && !totalMatches && (
        <p className={styles.error} role="alert">
          条目总数已变化（原先 {expectedTotal} 条，最新 {query.data.total}
          条）。请让 Agent 按最新内容重新提出继续运行的建议。
        </p>
      )}
      {query.data && !hashMatches && (
        <p className={styles.error} role="alert">
          预览内容已变化。请让 Agent 按最新内容重新提出继续运行的建议。
        </p>
      )}
      {query.data && (
        <>
          <div className={styles.tableWrap}>
            <table className={styles.table}>
              <thead>
                <tr>
                  <th>条目</th>
                  <th>来源 Job</th>
                  <th>冻结参数</th>
                </tr>
              </thead>
              <tbody>
                {query.data.items.map((item) => (
                  <tr key={item.position}>
                    <td>#{item.position + 1}</td>
                    <td>
                      <code>{item.source_job_id}</code>
                    </td>
                    <td>
                      <pre>
                        {Object.keys(item.params).length
                          ? JSON.stringify(item.params)
                          : '无参数'}
                      </pre>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
          <div className={styles.pagination}>
            <span>
              第 {cursors.length} 页 · 本页 {query.data.items.length} 条
            </span>
            <button
              type="button"
              disabled={cursors.length === 1 || query.isFetching}
              onClick={() => setCursors((current) => current.slice(0, -1))}
            >
              上一页
            </button>
            <button
              type="button"
              disabled={query.data.next_cursor == null || query.isFetching}
              onClick={() =>
                setCursors((current) =>
                  query.data.next_cursor == null
                    ? current
                    : [...current, query.data.next_cursor!]
                )
              }
            >
              下一页
            </button>
          </div>
        </>
      )}
    </section>
  )
}
