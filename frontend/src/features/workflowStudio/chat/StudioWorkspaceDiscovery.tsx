import { useState } from 'react'
import { useQuery } from '@tanstack/react-query'
import ErrorOutlineOutlinedIcon from '@mui/icons-material/ErrorOutlineOutlined'
import HomeOutlinedIcon from '@mui/icons-material/HomeOutlined'
import PlayArrowOutlinedIcon from '@mui/icons-material/PlayArrowOutlined'
import RefreshOutlinedIcon from '@mui/icons-material/RefreshOutlined'
import ShareOutlinedIcon from '@mui/icons-material/ShareOutlined'
import VisibilityOutlinedIcon from '@mui/icons-material/VisibilityOutlined'
import WorkspacesOutlinedIcon from '@mui/icons-material/WorkspacesOutlined'
import { fetchStudioTargetWorkflow } from '../../../api/studioAgentWorkspace'
import { toErrorMessage } from '../../../lib/queryError'
import { useStudioWorkspaceAccess } from './studioWorkspaceAccess'
import { requestStudioCompose } from './studioComposeEvents'
import styles from './StudioWorkspaceDiscovery.module.css'

export function StudioWorkspaceDiscovery({
  workspaceId,
  onCompose,
}: {
  workspaceId: string
  onCompose?: () => void
}) {
  const access = useStudioWorkspaceAccess()
  const [readTargetId, setReadTargetId] = useState<string | null>(null)
  const workflow = useQuery({
    queryKey: ['studio-target-workflow', workspaceId, readTargetId],
    queryFn: ({ signal }) =>
      fetchStudioTargetWorkflow(workspaceId, readTargetId!, signal),
    enabled: readTargetId !== null && access.discoveryReady,
    refetchOnWindowFocus: false,
  })

  function request(kind: 'share' | 'run', targetId: string, name: string) {
    if (!access.canRequest(targetId)) return
    const instruction =
      kind === 'share'
        ? `请读取 Workspace「${name}」当前可分享的发布包，并建议如何分享；先不要执行。`
        : `请读取 Workspace「${name}」的当前 Workflow 与可用输入，提出运行计划；先不要执行。`
    requestStudioCompose(instruction)
    onCompose?.()
  }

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
          disabled={access.isFetching || access.activeConfirmationId !== null}
          onClick={() => void access.refresh()}
        >
          <RefreshOutlinedIcon fontSize="inherit" />
        </button>
      </div>
      <div className={styles.content} data-testid="workspace-discovery-scroll">
        <p className={styles.intro}>
          当前 Workspace 是对话起点；读取或操作其他 Workspace
          时会看到明确目标，权限在每次操作前重新检查。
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
        {!access.isLoading && !access.error && (
          <div className={styles.workspaceList}>
            <article className={`${styles.workspaceCard} ${styles.homeCard}`}>
              <div className={styles.workspaceTitle}>
                <HomeOutlinedIcon fontSize="inherit" />
                <h3>{access.homeWorkspaceName}</h3>
                <span className={styles.homeBadge}>当前 Workspace</span>
              </div>
              {access.homeRole && (
                <span className={styles.role}>
                  {access.homeRole === 'viewer' ? '仅查看' : '可编辑'}
                </span>
              )}
              <p>读取其他 Workspace 不会改变这里的草稿与已发布内容。</p>
            </article>
            {access.targets.length === 0 && access.discoveryReady && (
              <p className={styles.empty}>没有其他可访问的 Workspace。</p>
            )}
            {access.targets.map((target) => {
              const canRequest = access.canRequest(target.id)
              return (
                <article className={styles.workspaceCard} key={target.id}>
                  <div className={styles.workspaceTitle}>
                    <WorkspacesOutlinedIcon fontSize="inherit" />
                    <h3>{target.name}</h3>
                    <span className={styles.targetBadge}>其他 Workspace</span>
                  </div>
                  <span className={styles.role}>
                    {target.effective_role === 'viewer' ? '仅查看' : '可编辑'}
                  </span>
                  <p>
                    {target.effective_role === 'viewer'
                      ? '可查看 Workflow、任务、日志与文本产物。'
                      : '可读取，并让 Agent 提出分享或运行建议；确认后才执行。'}
                  </p>
                  <div className={styles.cardActions}>
                    <button
                      type="button"
                      className={styles.secondaryButton}
                      disabled={!access.discoveryReady}
                      onClick={() => setReadTargetId(target.id)}
                    >
                      <VisibilityOutlinedIcon fontSize="inherit" />
                      读取
                    </button>
                    <button
                      type="button"
                      className={styles.secondaryButton}
                      disabled={!canRequest}
                      title={
                        canRequest ? undefined : '需要该 Workspace 的可编辑权限'
                      }
                      onClick={() => request('share', target.id, target.name)}
                    >
                      <ShareOutlinedIcon fontSize="inherit" />让 Agent 分享
                    </button>
                    <button
                      type="button"
                      className={styles.primaryButton}
                      disabled={!canRequest}
                      title={
                        canRequest ? undefined : '需要该 Workspace 的可编辑权限'
                      }
                      onClick={() => request('run', target.id, target.name)}
                    >
                      <PlayArrowOutlinedIcon fontSize="inherit" />让 Agent 运行
                    </button>
                  </div>
                </article>
              )
            })}
          </div>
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
