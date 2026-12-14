import HomeOutlinedIcon from '@mui/icons-material/HomeOutlined'
import WorkspacesOutlinedIcon from '@mui/icons-material/WorkspacesOutlined'
import type { StudioActionRequest } from '../../../api/studioAgentWorkspace'
import { useStudioWorkspaceAccess } from './studioWorkspaceAccess'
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
      <span className={styles.detailValue}>
        <code>{value}</code>
      </span>
    </div>
  )
}

export function actionDetails(request: StudioActionRequest) {
  const action = request.action
  const details: { label: string; value: string; full?: boolean }[] = [
    { label: 'Request ID', value: request.id },
    { label: 'Payload SHA-256', value: request.payload_hash, full: true },
  ]
  if (action.kind === 'package_share_create') {
    details.push(
      { label: '源发布包', value: `#${action.source_package_id}` },
      {
        label: 'Package manifest SHA-256',
        value: action.expected_package_manifest_hash,
        full: true,
      }
    )
  } else if (action.kind === 'run_expansion_resume') {
    details.push(
      { label: 'Run ID', value: action.run_id },
      { label: 'items_total', value: String(action.items_total) },
      {
        label: 'Preview content SHA-256',
        value: action.planning_content_hash,
        full: true,
      }
    )
  } else if (action.kind === 'run_create') {
    details.push({ label: '输入条目数', value: String(action.items.length) })
    if (request.result?.run_id) {
      details.push(
        { label: 'Run ID', value: request.result.run_id },
        {
          label: 'Planning 状态 / items_total',
          value: `${request.result.batch_status ?? 'unknown'} / ${request.result.items_total ?? '—'}`,
        }
      )
    }
  } else if (action.kind === 'release_manifest_update') {
    details.push(
      { label: '期望 revision', value: String(action.expected_revision) },
      {
        label: 'Manifest SHA-256',
        value: action.expected_manifest_hash,
        full: true,
      }
    )
  } else if (action.kind === 'release_package_create') {
    details.push(
      {
        label: '期望发布清单 revision',
        value: String(action.expected_release_manifest_revision),
      },
      {
        label: 'Manifest SHA-256',
        value: action.expected_release_manifest_hash,
        full: true,
      }
    )
  }
  return details
}

export function StudioAgentActionRequestDetails({
  request,
  homeWorkspaceId,
  includeConfirmationKey = false,
  confirmationKey,
}: {
  request: StudioActionRequest
  homeWorkspaceId: string
  includeConfirmationKey?: boolean
  confirmationKey?: string
}) {
  const access = useStudioWorkspaceAccess()
  const action = request.action
  const sourceId =
    action.kind === 'package_share_create'
      ? action.source_workspace_id
      : homeWorkspaceId
  const sourceRole = access.roleFor(sourceId) ?? '不可访问'
  const targetRole = access.roleFor(request.target_workspace_id) ?? '不可访问'
  const details = actionDetails(request)
  if (includeConfirmationKey && confirmationKey) {
    details.push({
      label: '确认幂等键',
      value: confirmationKey,
      full: true,
    })
  }
  return (
    <>
      <div className={styles.routeSummary}>
        <div className={styles.routeEndpoint}>
          <span className={styles.endpointLabel}>
            <HomeOutlinedIcon fontSize="inherit" />源 ·{' '}
            {sourceId === homeWorkspaceId ? 'Home' : 'Source'}
          </span>
          <strong>{access.nameFor(sourceId)}</strong>
          <p>当前 effective_role={sourceRole} · 确认时重新检查</p>
        </div>
        <div className={styles.routeEndpoint}>
          <span className={styles.endpointLabel}>
            <WorkspacesOutlinedIcon fontSize="inherit" />
            目标 · Target
          </span>
          <strong>{access.nameFor(request.target_workspace_id)}</strong>
          <p>当前 effective_role={targetRole} · 确认时重新检查</p>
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
