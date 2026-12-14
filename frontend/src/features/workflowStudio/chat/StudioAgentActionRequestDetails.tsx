import HomeOutlinedIcon from '@mui/icons-material/HomeOutlined'
import WorkspacesOutlinedIcon from '@mui/icons-material/WorkspacesOutlined'
import type { StudioActionRequest } from '../../../api/studioAgentWorkspace'
import {
  useStudioWorkspaceAccess,
  type StudioWorkspaceAccess,
} from './studioWorkspaceAccess'
import {
  authoringActionDetails,
  isStudioAuthoringRequest,
} from './studioAgentAuthoringChanges'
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

export function actionWorkspaceName(
  access: StudioWorkspaceAccess,
  workspaceId: string
): string {
  const name = access.nameFor(workspaceId)
  return name === workspaceId ? '该 Workspace' : name
}

export function actionDetails(request: StudioActionRequest) {
  const action = request.action
  if (isStudioAuthoringRequest(request))
    return authoringActionDetails(request.action)
  const details: { label: string; value: string; full?: boolean }[] = []
  if (action.kind === 'package_share_create') {
    details.push({ label: '发布包', value: `#${action.source_package_id}` })
  } else if (action.kind === 'run_expansion_resume') {
    details.push({ label: '本次继续', value: `${action.items_total} 个条目` })
  } else if (action.kind === 'run_create') {
    details.push({ label: '输入条目', value: `${action.items.length} 个` })
    if (request.result?.items_total != null) {
      details.push({
        label: '已生成计划',
        value: `${request.result.items_total} 个待确认条目`,
      })
    }
  } else if (action.kind === 'release_manifest_update') {
    details.push({
      label: `发布输出（${action.artifact_names.length} 个）`,
      value: action.artifact_names.join('、') || '空清单',
      full: true,
    })
  } else if (action.kind === 'release_package_create') {
    details.push(
      {
        label: '任务范围',
        value: action.job_ids?.length
          ? `${action.job_ids.length} 个指定任务`
          : '按当前筛选条件',
      },
      {
        label: '基于发布清单',
        value: `第 ${action.expected_release_manifest_revision} 版`,
      }
    )
  }
  return details
}

export function StudioAgentActionRequestDetails({
  request,
  homeWorkspaceId,
}: {
  request: StudioActionRequest
  homeWorkspaceId: string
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
  const details = actionDetails(request)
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
