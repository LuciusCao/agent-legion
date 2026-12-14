import type { WorkflowRevisionSummary } from '../../../types'
import styles from './WorkflowPublishReviewDialog.module.css'

type Props = {
  activeRevision: WorkflowRevisionSummary | null
  nextVersion: number
  createsRevision?: boolean
}

export function WorkflowPublishReviewDialogMeta({
  activeRevision,
  nextVersion,
  createsRevision = true,
}: Props) {
  return (
    <div className={styles.metaGrid}>
      <div className={styles.metaRow}>
        <span className={styles.metaLabel}>版本</span>
        <span className={styles.metaValue}>
          {createsRevision
            ? `当前已发布 v${activeRevision?.version ?? '-'} → 发布后 v${nextVersion}`
            : `继续使用当前已发布 v${activeRevision?.version ?? '-'}（不创建 Workflow 新版本）`}
        </span>
      </div>
    </div>
  )
}
