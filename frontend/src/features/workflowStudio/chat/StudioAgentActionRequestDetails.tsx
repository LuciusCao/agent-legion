import HomeOutlinedIcon from '@mui/icons-material/HomeOutlined'
import WorkspacesOutlinedIcon from '@mui/icons-material/WorkspacesOutlined'
import type { StudioActionRequest } from '../../../api/studioAgentWorkspace'
import { useStudioWorkspaceAccess } from './studioWorkspaceAccess'
import { actionDetails, actionWorkspaceName } from './studioAgentActionDetails'

export { actionDetails, actionWorkspaceName }
import styles from './StudioAgentActionRequest.module.css'

function Detail({
  label,
  value,
  full = false,
}: {
  label: string
  value: string
  full?: boolean
}) {
  return (
    <div
      className={
        full ? `${styles.detailItem} ${styles.detailFull}` : styles.detailItem
      }
    >
      <span className={styles.detailLabel}>{label}</span>
      <span className={styles.detailValue}>{value}</span>
    </div>
  )
}

export function StudioAgentActionRequestDetails({
  request,
  homeWorkspaceId,
  completionVisible = request.status === 'confirmed',
}: {
  request: StudioActionRequest
  homeWorkspaceId: string
  completionVisible?: boolean
}) {
  const access = useStudioWorkspaceAccess()
  const action = request.action
  const sourceId =
    action.kind === 'package_share_create'
      ? action.source_workspace_id
      : homeWorkspaceId
  const roleLabel = (workspaceId: string) => {
    const role = access.roleFor(workspaceId)
    if (role === null) return '无法访问'
    return role === 'viewer' ? '仅查看' : '可编辑'
  }
  const details = actionDetails(request, completionVisible)
  const sharing = action.kind === 'package_share_create'
  return (
    <>
      <div
        className={`${styles.routeSummary} ${sharing ? styles.routeSummaryPair : ''}`}
      >
        {sharing && (
          <div className={styles.routeEndpoint}>
            <span className={styles.endpointLabel}>
              <HomeOutlinedIcon fontSize="inherit" />
              分享自
            </span>
            <strong>{actionWorkspaceName(access, sourceId)}</strong>
            <p>{roleLabel(sourceId)}</p>
          </div>
        )}
        <div className={styles.routeEndpoint}>
          <span className={styles.endpointLabel}>
            <WorkspacesOutlinedIcon fontSize="inherit" />
            {sharing
              ? '分享到'
              : action.kind.startsWith('run_')
                ? '运行于'
                : action.kind === 'node_code_publish'
                  ? '发布到'
                  : '保存到'}
          </span>
          <strong>
            {actionWorkspaceName(access, request.target_workspace_id)}
          </strong>
          <p>{roleLabel(request.target_workspace_id)}</p>
        </div>
      </div>
      <div className={styles.detailGrid}>
        {details.map((detail) => (
          <Detail key={detail.label} {...detail} />
        ))}
      </div>
    </>
  )
}
