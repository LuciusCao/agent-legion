import { useState } from 'react'
import CheckCircleOutlinedIcon from '@mui/icons-material/CheckCircleOutlined'
import HistoryOutlinedIcon from '@mui/icons-material/HistoryOutlined'
import TuneOutlinedIcon from '@mui/icons-material/TuneOutlined'
import { WorkflowStudioErrorDetails } from '../shared/WorkflowStudioErrorDetails'
import { WorkflowRuntimeVersionsDialog } from '../inspector/WorkflowRuntimeVersionsDialog'
import { useAgentPublishNoticeStore } from '../shared/agentPublishNoticeStore'
import { useStudioStateOptional } from '../shared/studioStateContext'
import {
  computeDraftChannels,
  formatRuntimeKey,
  runtimeCardSettlementKey,
  runtimeValueAt,
} from './draftChannelSplit'
import { useRuntimeCardSettlement } from './runtimeCardSettlement'
import { RuntimeConfigApplyControl } from './RuntimeConfigApplyControl'
import type { MergedWorkflowDraft } from './studioChatDraftEvents'
import { StudioDraftCardHeader } from './StudioDraftCardHeader'
import { WorkflowDraftCard } from './WorkflowDraftCard'
import { WorkflowDraftPublishButton } from './WorkflowDraftPublishButton'
import styles from './StudioChatPanel.module.css'
import splitStyles from './draftChannelSplit.module.css'

/** 同一 agent 建议的双卡栈（M65 拆卡，两个渲染点共用）：运行配置卡固定
 * 在前、Workflow 草稿卡在后；卡间距对齐消息流节奏（.messages gap 10px）。
 * 两卡各自内部判空（无差异/无上下文时返回 null），栈随之自然塌缩。 */
export function WorkflowProposalCards(props: {
  draft: MergedWorkflowDraft
  workspaceId: string
  sessionId: string
  onApply: (yaml: string) => void
}) {
  return (
    <div className={splitStyles.cardStack}>
      <RuntimeConfigCard
        draft={props.draft}
        workspaceId={props.workspaceId}
        sessionId={props.sessionId}
      />
      <WorkflowDraftCard
        draft={props.draft}
        workspaceId={props.workspaceId}
        sessionId={props.sessionId}
        onApply={props.onApply}
      />
    </div>
  )
}

function formatSavedAt(ms: number): string {
  return new Date(ms).toLocaleTimeString('zh-CN', { hour12: false })
}

/**
 * M65 拆卡（用户确认原型）：「运行配置变更」卡——agent 建议的 runtime 键
 * diff（相对最新生效基线）+「应用并生效」（即改即存、追加配置版本、不进
 * revision）+「版本历史」入口；无结构卡时，pending Agent 发布请求也在此
 * 进入共享审阅 Dialog。与「Workflow 草稿」卡操作对象不相交，固定
 * 呈现在前。应用成功后转入「已生效 · vN」落定态（用户拍板：卡片不消失，
 * 建议原文灰色备查）；无 studio 上下文、解析失败、无 runtime 差异且未落定
 * 时不渲染（由 Workflow 草稿卡回落经典形态）。
 */
export function RuntimeConfigCard(props: {
  draft: MergedWorkflowDraft
  workspaceId: string
  sessionId: string
}) {
  const studio = useStudioStateOptional()
  const publishRequestPending = useAgentPublishNoticeStore(
    (state) => state.pendingRequestId !== null
  )
  const [historyOpen, setHistoryOpen] = useState(false)
  const cardKey = runtimeCardSettlementKey(props.workspaceId, props.draft)
  const settlement = useRuntimeCardSettlement(cardKey)
  const channels = computeDraftChannels({
    proposalYaml: props.draft.yaml,
    originalYaml: studio?.originalYaml,
    currentDraftYaml: studio?.draftYaml ?? '',
  })
  if (!studio || !channels) return null
  if (!settlement && channels.runtimeKeys.length === 0) return null

  const historyButton = (
    <button
      type="button"
      className={`${styles.draftButton} ${splitStyles.btnWithIcon}`}
      onClick={() => setHistoryOpen(true)}
    >
      {/* fontSize="inherit"（= 按钮 12px 文本同号）：MUI 默认 24px 会撑高
          按钮行（review 实锤）；inline-flex 行内居中不对 line box 充气。 */}
      <HistoryOutlinedIcon fontSize="inherit" />
      版本历史
    </button>
  )
  const shownKeys = settlement?.savedKeys ?? channels.runtimeKeys
  // 徽标文案（落定态带版本号）；徽标本身在标题行作独立 flex 子项渲染。
  const badgeText = !settlement
    ? '运行通道 · 立即生效'
    : settlement.version !== null
      ? `已生效 · v${settlement.version}`
      : '已生效'

  return (
    <div className={styles.draftCard}>
      {/* 标题行与 Workflow 草稿卡同式（深色标题 + 蓝色图标），通道身份只由
          右侧小徽标表达（review 实锤：标题不用绿色）。 */}
      <StudioDraftCardHeader
        icon={TuneOutlinedIcon}
        tone="workflow"
        badge={
          <span className={`${splitStyles.badge} ${splitStyles.badgeRuntime}`}>
            {badgeText}
          </span>
        }
      >
        运行配置变更
      </StudioDraftCardHeader>
      <div className={styles.draftMeta}>
        {settlement
          ? `agent 建议的运行配置修改 · 已于 ${formatSavedAt(settlement.savedAt)} 生效`
          : `agent 建议的运行配置修改 · 相对当前生效配置（${channels.runtimeKeys.length} 项）`}
      </div>
      <div className={splitStyles.body}>
        {shownKeys.map((key) => (
          <div
            key={key}
            className={
              settlement
                ? `${splitStyles.diffRow} ${splitStyles.diffRowSettled}`
                : splitStyles.diffRow
            }
          >
            <span className={splitStyles.diffField}>
              {formatRuntimeKey(key)}
            </span>
            <span>→</span>
            <span className={splitStyles.diffValue}>
              {runtimeValueAt(channels.proposal, key)}
            </span>
          </div>
        ))}
      </div>
      {settlement ? (
        <div className={`${splitStyles.hint} ${splitStyles.hintSettled}`}>
          <CheckCircleOutlinedIcon />
          {settlement.version !== null
            ? `已对新执行生效（配置版本 v${settlement.version}）；生效前的建议原文保留在此备查。`
            : '已对新执行生效；生效前的建议原文保留在此备查。'}
        </div>
      ) : (
        <div className={splitStyles.hint}>
          应用后立即对新执行生效并追加一条配置版本，不创建新
          revision；进行中的任务不受影响。
        </div>
      )}
      <WorkflowStudioErrorDetails runtimeError={studio.runtimeError} />
      <div className={`${styles.draftActions} ${splitStyles.actions}`}>
        {!settlement && (
          <RuntimeConfigApplyControl
            studio={studio}
            draftYaml={props.draft.yaml}
            workspaceId={props.workspaceId}
            cardKey={cardKey}
            savedKeys={channels.runtimeKeys}
            identity={JSON.stringify([
              props.sessionId,
              props.workspaceId,
              cardKey,
              props.draft.yaml,
            ])}
          />
        )}
        {publishRequestPending && channels.structuralCount === 0 && (
          <WorkflowDraftPublishButton />
        )}
        {historyButton}
      </div>
      <WorkflowRuntimeVersionsDialog
        open={historyOpen}
        workspaceId={props.workspaceId}
        readOnly={studio.viewMode === 'revision'}
        onClose={() => setHistoryOpen(false)}
      />
    </div>
  )
}
