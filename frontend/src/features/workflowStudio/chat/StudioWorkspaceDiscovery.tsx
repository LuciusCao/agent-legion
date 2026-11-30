import { useState } from 'react'
import { useQuery } from '@tanstack/react-query'
import CloseOutlinedIcon from '@mui/icons-material/CloseOutlined'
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
  onClose,
  variant = 'inline',
}: {
  workspaceId: string
  onClose?: () => void
  variant?: 'inline' | 'drawer'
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
        ? `请读取目标 workspace「${name}」（${targetId}）的当前可分享发布包，为我创建一个 Share 待确认请求；不要直接分享。`
        : `请读取目标 workspace「${name}」（${targetId}）的当前 workflow 与可用输入，为我创建 run_create 待确认请求；不要直接运行。`
    requestStudioCompose(instruction)
    onClose?.()
  }

  return (
    <aside
      className={
        variant === 'drawer'
          ? `${styles.panel} ${styles.drawerPanel}`
          : styles.panel
      }
      aria-label="Workspace 发现"
    >
      <div className={styles.header}>
        <WorkspacesOutlinedIcon fontSize="small" aria-hidden="true" />
        <h2>Workspace 发现</h2>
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
        {onClose && (
          <button
            type="button"
            className={styles.iconButton}
            aria-label="关闭 Workspace 发现"
            onClick={onClose}
          >
            <CloseOutlinedIcon fontSize="inherit" />
          </button>
        )}
      </div>
      <div className={styles.content} data-testid="workspace-discovery-scroll">
        <p className={styles.intro}>
          Home 是当前对话范围；target
          每次显式授权。角色与权限在请求和确认时重新检查。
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
              <p>旧角色已失效；重新加载成功前不能创建请求或发送对话。</p>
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
                <span className={styles.homeBadge}>Home</span>
              </div>
              {access.homeRole && (
                <span className={styles.role}>
                  effective_role={access.homeRole}
                </span>
              )}
              <p>现有 Home 草稿与发布流程不因 target 发现而扩大。</p>
            </article>
            {access.targets.length === 0 && access.discoveryReady && (
              <p className={styles.empty}>没有可访问的 target workspace。</p>
            )}
            {access.targets.map((target) => {
              const canRequest = access.canRequest(target.id)
              return (
                <article className={styles.workspaceCard} key={target.id}>
                  <div className={styles.workspaceTitle}>
                    <WorkspacesOutlinedIcon fontSize="inherit" />
                    <h3>{target.name}</h3>
                    <span className={styles.targetBadge}>Target</span>
                  </div>
                  <span className={styles.role}>
                    effective_role={target.effective_role}
                  </span>
                  <p>
                    {target.effective_role === 'viewer'
                      ? '只读 workflow、job、日志与文本产物。'
                      : '只读 + 可发起待确认请求；无直接 target authoring。'}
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
                      title={canRequest ? undefined : '需要 target editor 权限'}
                      onClick={() => request('share', target.id, target.name)}
                    >
                      <ShareOutlinedIcon fontSize="inherit" />
                      Share 请求
                    </button>
                    <button
                      type="button"
                      className={styles.primaryButton}
                      disabled={!canRequest}
                      title={canRequest ? undefined : '需要 target editor 权限'}
                      onClick={() => request('run', target.id, target.name)}
                    >
                      <PlayArrowOutlinedIcon fontSize="inherit" />
                      Run 请求
                    </button>
                  </div>
                </article>
              )
            })}
          </div>
        )}
        {readTargetId && access.discoveryReady && (
          <section className={styles.readResult} aria-label="Target 只读结果">
            {workflow.isLoading && <p>正在读取 active workflow…</p>}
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
                    ? `Active revision v${workflow.data.revision?.version ?? '—'} · ${workflow.data.workflow?.label ?? workflow.data.workflow_key ?? '当前 workflow'}`
                    : '尚未发布 active workflow。'}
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
