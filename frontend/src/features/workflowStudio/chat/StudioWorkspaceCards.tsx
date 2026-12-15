import type { RefObject } from 'react'
import HomeOutlinedIcon from '@mui/icons-material/HomeOutlined'
import PlayArrowOutlinedIcon from '@mui/icons-material/PlayArrowOutlined'
import ShareOutlinedIcon from '@mui/icons-material/ShareOutlined'
import SwapHorizOutlinedIcon from '@mui/icons-material/SwapHorizOutlined'
import VisibilityOutlinedIcon from '@mui/icons-material/VisibilityOutlined'
import WorkspacesOutlinedIcon from '@mui/icons-material/WorkspacesOutlined'
import type { StudioAccessibleWorkspace } from '../../../api/studioAgentWorkspace'
import { requestStudioCompose } from './studioComposeEvents'
import { useStudioWorkspaceAccess } from './studioWorkspaceAccess'
import styles from './StudioWorkspaceDiscovery.module.css'

export function StudioWorkspaceCards({
  currentCardRef,
  onRead,
  onCompose,
}: {
  currentCardRef: RefObject<HTMLElement>
  onRead: (workspaceId: string) => void
  onCompose?: () => void
}) {
  const access = useStudioWorkspaceAccess()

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
    <div className={styles.workspaceList}>
      <article
        ref={currentCardRef}
        tabIndex={-1}
        aria-label={`当前创作 Workspace：${access.homeWorkspaceName}`}
        className={`${styles.workspaceCard} ${styles.homeCard}`}
      >
        <div className={styles.workspaceTitle}>
          <HomeOutlinedIcon fontSize="inherit" />
          <h3>{access.homeWorkspaceName}</h3>
          <span className={styles.homeBadge}>当前创作 Workspace</span>
        </div>
        {access.homeRole && (
          <span className={styles.role}>
            {access.homeRole === 'viewer' ? '仅查看' : '可编辑'}
          </span>
        )}
        <p>后续新创作默认在这里进行；既有定向请求仍保持原目标。</p>
      </article>
      {access.targets.length === 0 && access.discoveryReady && (
        <p className={styles.empty}>没有其他可访问的 Workspace。</p>
      )}
      {access.targets.map((target) => (
        <TargetCard
          key={target.id}
          target={target}
          onRead={onRead}
          onRequest={request}
        />
      ))}
    </div>
  )
}

function TargetCard({
  target,
  onRead,
  onRequest,
}: {
  target: StudioAccessibleWorkspace
  onRead: (workspaceId: string) => void
  onRequest: (kind: 'share' | 'run', targetId: string, name: string) => void
}) {
  const access = useStudioWorkspaceAccess()
  const canRequest = access.canRequest(target.id)
  const canSwitchHome = access.canSwitchHome(target.id)
  return (
    <article className={styles.workspaceCard}>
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
          ? '可查看 Workflow、任务、日志与文本产物；不会获得创作写权限。'
          : '可切换为创作 Home，或让 Agent 提出分享/运行建议；写入仍需确认。'}
      </p>
      <div className={styles.cardActions}>
        <button
          type="button"
          className={styles.secondaryButton}
          disabled={!canSwitchHome}
          title={
            canSwitchHome
              ? undefined
              : target.effective_role === 'viewer'
                ? '需要该 Workspace 的可编辑权限；查看不需要切换 Home'
                : '需选择空闲会话，且当前没有其他确认或切换'
          }
          onClick={() => void access.switchHome(target.id)}
        >
          <SwapHorizOutlinedIcon fontSize="inherit" />
          {access.switchingWorkspaceId === target.id
            ? '正在切换…'
            : '切到这里创作'}
        </button>
        <button
          type="button"
          className={styles.secondaryButton}
          disabled={!access.discoveryReady}
          onClick={() => onRead(target.id)}
        >
          <VisibilityOutlinedIcon fontSize="inherit" />
          读取
        </button>
        <button
          type="button"
          className={styles.secondaryButton}
          disabled={!canRequest}
          title={canRequest ? undefined : '需要该 Workspace 的可编辑权限'}
          onClick={() => onRequest('share', target.id, target.name)}
        >
          <ShareOutlinedIcon fontSize="inherit" />让 Agent 分享
        </button>
        <button
          type="button"
          className={styles.primaryButton}
          disabled={!canRequest}
          title={canRequest ? undefined : '需要该 Workspace 的可编辑权限'}
          onClick={() => onRequest('run', target.id, target.name)}
        >
          <PlayArrowOutlinedIcon fontSize="inherit" />让 Agent 运行
        </button>
      </div>
    </article>
  )
}
