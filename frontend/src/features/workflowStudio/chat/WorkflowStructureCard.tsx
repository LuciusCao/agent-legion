import AccountTreeOutlinedIcon from '@mui/icons-material/AccountTreeOutlined'
import CampaignOutlinedIcon from '@mui/icons-material/CampaignOutlined'
import { combineYamlStructureRuntime } from '../shared/workflowRuntimeSlice'
import { useStudioStateOptional } from '../shared/studioStateContext'
import { useAgentPublishNoticeStore } from '../shared/agentPublishNoticeStore'
import { StudioDraftCardHeader } from './StudioDraftCardHeader'
import { useWorkflowDraftDiffDialog } from './WorkflowDraftDiffDialog'
import { WorkflowDraftStaleHint } from './WorkflowDraftPublishAction'
import { WorkflowDraftPublishButton } from './WorkflowDraftPublishButton'
import { WorkflowDraftSaveButton } from './WorkflowDraftSaveButton'
import type { DraftChannels } from './draftChannelSplit'
import type { MergedWorkflowDraft } from './studioChatDraftEvents'
import styles from './StudioChatPanel.module.css'
import splitStyles from './draftChannelSplit.module.css'

/* M65 拆卡（用户确认原型）：「Workflow 草稿」卡的结构形态——只承载结构变更：
 * 查看 diff / 保存 Workflow 草稿（结构切片进编辑器草稿，保留当前 runtime
 * 切片）/ 发布新版本；保存与发布分别确认。
 * 发布请求挂起时顶部给引导条：复核框只含结构、运行配置卡无需先处理
 * （两卡操作对象不相交，发布不等待 runtime 卡）。 */
export function WorkflowStructureCard(props: {
  draft: MergedWorkflowDraft
  workspaceId: string
  channels: DraftChannels
  sessionId: string
  onApply: (yaml: string) => void
}) {
  const studio = useStudioStateOptional()
  const publishRequestPending = useAgentPublishNoticeStore(
    (state) => state.pendingRequestId !== null
  )
  const diffDialog = useWorkflowDraftDiffDialog({
    workspaceId: props.workspaceId,
    draftYaml: props.draft.yaml,
  })
  const structural = props.channels.structural

  return (
    <div className={styles.draftCard}>
      <StudioDraftCardHeader
        icon={AccountTreeOutlinedIcon}
        tone="workflow"
        badge={
          <span
            className={`${splitStyles.badge} ${splitStyles.badgeStructure}`}
          >
            结构通道 · 发布生效
          </span>
        }
      >
        Workflow 草稿
      </StudioDraftCardHeader>
      <div className={styles.draftMeta}>
        {props.draft.compareMeta ?? 'agent 产出的定义草稿'}
        {props.draft.validated ? ' · 校验通过' : ' · 未通过校验'}
        {` · 仅结构变更（${props.channels.structuralCount} 项）`}
      </div>
      {publishRequestPending && (
        <div className={splitStyles.pendingBanner} role="note">
          <CampaignOutlinedIcon />
          <div>
            <b>Agent 已准备好本次结构变更。</b>
            点击下方「发布 Agent
            建议」核对并发布；上方「运行配置变更」卡无需先处理，运行配置可独立保存生效。
          </div>
        </div>
      )}
      <div className={splitStyles.body}>
        {structural.nodeKeys.map((key) => (
          <div key={key} className={splitStyles.diffRow}>
            <span className={splitStyles.diffField}>{key}</span>
          </div>
        ))}
        {structural.edgesChanged && (
          <div className={splitStyles.diffRow}>
            <span className={splitStyles.diffField}>连线（edges）</span>
          </div>
        )}
        {structural.otherChanged && (
          <div className={splitStyles.diffRow}>
            <span className={splitStyles.diffField}>
              顶层声明（label / intake 等）
            </span>
          </div>
        )}
      </div>
      <div className={splitStyles.hint}>
        保存草稿只更新未发布内容；点击「发布」后才生成新版本，不影响当前生效的运行配置。
      </div>
      <div className={`${styles.draftActions} ${splitStyles.actions}`}>
        <button
          type="button"
          className={styles.draftButton}
          onClick={diffDialog.openDialog}
        >
          查看 diff
        </button>
        <WorkflowDraftSaveButton
          onApply={() => {
            if (studio)
              props.onApply(
                combineYamlStructureRuntime(props.draft.yaml, studio.draftYaml)
              )
          }}
          identity={JSON.stringify([
            props.sessionId,
            props.workspaceId,
            props.draft.anchorToolCallId ?? props.draft.anchorMessageId,
            props.draft.draftHash,
            props.draft.yaml,
          ])}
        />
        <WorkflowDraftPublishButton />
      </div>
      <WorkflowDraftStaleHint
        draftYaml={props.draft.yaml}
        draftHash={props.draft.draftHash}
      />
      {diffDialog.dialog}
    </div>
  )
}
