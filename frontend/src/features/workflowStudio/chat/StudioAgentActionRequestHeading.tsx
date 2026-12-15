import CheckCircleOutlineOutlinedIcon from '@mui/icons-material/CheckCircleOutlineOutlined'
import LockOutlinedIcon from '@mui/icons-material/LockOutlined'
import PlayArrowOutlinedIcon from '@mui/icons-material/PlayArrowOutlined'
import ShareOutlinedIcon from '@mui/icons-material/ShareOutlined'
import type { StudioActionRequest } from '../../../api/studioAgentWorkspace'
import { actionKindLabel } from './studioAgentActionRequests'
import type { actionStatusPresentation } from './studioAgentActionPresentation'
import styles from './StudioAgentActionRequest.module.css'

export function StudioAgentActionRequestHeading({
  request,
  completionVisible,
  statusView,
  tone,
}: {
  request: StudioActionRequest
  completionVisible: boolean
  statusView: ReturnType<typeof actionStatusPresentation>
  tone: string
}) {
  const HeadingIcon =
    completionVisible && request.status === 'confirmed'
      ? CheckCircleOutlineOutlinedIcon
      : request.action.kind === 'package_share_create'
        ? ShareOutlinedIcon
        : request.action.kind.includes('run')
          ? PlayArrowOutlinedIcon
          : LockOutlinedIcon
  return (
    <div className={styles.heading}>
      <HeadingIcon fontSize="small" aria-hidden="true" />
      <div className={styles.headingMain}>
        <div className={styles.titleLine}>
          <span className={styles.title}>{actionKindLabel(request)}</span>
          <span className={`${styles.statusBadge} ${styles[tone]}`}>
            {statusView.label}
          </span>
        </div>
        <p className={styles.subtitle}>{statusView.subtitle}</p>
      </div>
    </div>
  )
}
