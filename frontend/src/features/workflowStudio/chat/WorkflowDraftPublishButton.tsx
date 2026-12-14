import { useStudioStateOptional } from '../shared/studioStateContext'
import { useAgentPublishNoticeStore } from '../shared/agentPublishNoticeStore'
import { publishDisabledReason } from './WorkflowDraftPublishAction'
import styles from './StudioChatPanel.module.css'

export function WorkflowDraftPublishButton() {
  const studio = useStudioStateOptional()
  const pendingRequestId = useAgentPublishNoticeStore(
    (state) => state.pendingRequestId
  )
  const openReview = useAgentPublishNoticeStore((state) => state.openReview)
  if (!studio) return null
  const disabledReason =
    studio.publishing || !pendingRequestId
      ? publishDisabledReason(studio)
      : null
  const label = pendingRequestId
    ? studio.createsRevision === false
      ? '保存 Agent 运行配置'
      : '发布 Agent 建议'
    : studio.createsRevision === false
      ? '保存运行配置'
      : '发布新版本'
  return (
    <span title={disabledReason ?? undefined}>
      <button
        type="button"
        className={styles.draftButton}
        disabled={disabledReason !== null}
        onClick={() => {
          if (pendingRequestId) openReview(pendingRequestId)
          else studio.requestPublish()
        }}
      >
        {label}
      </button>
    </span>
  )
}
