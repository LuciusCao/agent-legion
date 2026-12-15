import { useEffect, useRef, useState } from 'react'
import { useQuery } from '@tanstack/react-query'
import ErrorOutlineOutlinedIcon from '@mui/icons-material/ErrorOutlineOutlined'
import RefreshOutlinedIcon from '@mui/icons-material/RefreshOutlined'
import WorkspacesOutlinedIcon from '@mui/icons-material/WorkspacesOutlined'
import { fetchStudioTargetWorkflow } from '../../../api/studioAgentWorkspace'
import { toErrorMessage } from '../../../lib/queryError'
import { useStudioWorkspaceAccess } from './studioWorkspaceAccess'
import { StudioWorkspaceCards } from './StudioWorkspaceCards'
import styles from './StudioWorkspaceDiscovery.module.css'

export function StudioWorkspaceDiscovery({
  workspaceId,
  onCompose,
}: {
  workspaceId: string
  onCompose?: () => void
}) {
  const access = useStudioWorkspaceAccess()
  const currentCard = useRef<HTMLElement>(null)
  const previousHome = useRef<string | null>(null)
  const homeId = access.homeWorkspace?.id ?? access.homeWorkspaceName
  useEffect(() => {
    if (access.isLoading || !currentCard.current) return
    if (previousHome.current && previousHome.current !== homeId)
      currentCard.current.focus()
    previousHome.current = homeId
  }, [access.isLoading, homeId])
  const [readTargetId, setReadTargetId] = useState<string | null>(null)
  const workflow = useQuery({
    queryKey: ['studio-target-workflow', workspaceId, readTargetId],
    queryFn: ({ signal }) =>
      fetchStudioTargetWorkflow(workspaceId, readTargetId!, signal),
    enabled: readTargetId !== null && access.discoveryReady,
    refetchOnWindowFocus: false,
  })

  return (
    <aside className={styles.panel} aria-label="Workspace 权限">
      <div className={styles.header}>
        <WorkspacesOutlinedIcon fontSize="small" aria-hidden="true" />
        <h2>Workspace 权限</h2>
        <button
          type="button"
          className={styles.iconButton}
          aria-label="重新加载 workspaces"
          title="重新加载 workspaces"
          disabled={
            access.isFetching ||
            access.activeConfirmationId !== null ||
            access.switchingWorkspaceId !== null
          }
          onClick={() => void access.refresh()}
        >
          <RefreshOutlinedIcon fontSize="inherit" />
        </button>
      </div>
      <div className={styles.content} data-testid="workspace-discovery-scroll">
        <p className={styles.intro}>
          当前创作 Workspace
          决定后续新创作的默认归属；切换保留这段会话的历史与上下文，
          权限在每次操作前重新检查。
        </p>
        {access.isLoading && (
          <div aria-label="正在加载 workspaces">
            <div className={styles.skeleton} />
            <div className={styles.skeleton} />
          </div>
        )}
        {access.error && (
          <div className={styles.errorCard} role="alert">
            <ErrorOutlineOutlinedIcon fontSize="small" />
            <div>
              <strong>无法获取可访问 workspace</strong>
              <p>{toErrorMessage(access.error)}</p>
              <p>旧权限已失效；重新加载成功前不能操作或发送对话。</p>
            </div>
            <button
              type="button"
              className={styles.primaryButton}
              disabled={access.isFetching}
              onClick={() => void access.refresh()}
            >
              <RefreshOutlinedIcon fontSize="inherit" />
              重新加载
            </button>
          </div>
        )}
        {access.switchError && !access.error && (
          <div className={styles.errorCard} role="alert">
            <ErrorOutlineOutlinedIcon fontSize="small" />
            <div>
              <strong>Home Workspace 切换失败</strong>
              <p>{toErrorMessage(access.switchError)}</p>
              <p>请核对最新权限与代次后重试；已接受的同一切换不会重复执行。</p>
            </div>
          </div>
        )}
        {!access.isLoading && !access.error && (
          <StudioWorkspaceCards
            currentCardRef={currentCard}
            onRead={setReadTargetId}
            onCompose={onCompose}
          />
        )}
        {readTargetId && access.discoveryReady && (
          <section
            className={styles.readResult}
            aria-label="Workspace 只读内容"
          >
            {workflow.isLoading && <p>正在读取已发布 Workflow…</p>}
            {workflow.error && (
              <p role="alert">读取失败：{toErrorMessage(workflow.error)}</p>
            )}
            {workflow.data && (
              <>
                <strong>
                  {
                    access.targets.find((target) => target.id === readTargetId)
                      ?.name
                  }
                </strong>
                <p>
                  {workflow.data.state === 'active'
                    ? `已发布 Workflow v${workflow.data.revision?.version ?? '—'} · ${workflow.data.workflow?.label ?? readTargetId}`
                    : '尚未发布 Workflow。'}
                </p>
                <span>只读回执 · 不含授权元数据或下载凭据</span>
              </>
            )}
          </section>
        )}
      </div>
    </aside>
  )
}
