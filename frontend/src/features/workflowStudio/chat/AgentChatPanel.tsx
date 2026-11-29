import type { ReactNode } from 'react'
import type { StudioChat } from './useStudioChat'
import { useStudioChatQueue } from './useStudioChatQueue'
import { StudioChatMessageList } from './StudioChatMessageList'
import { agentConfigView } from './agentConfigView'
import { AgentChatStatusStrip } from './AgentChatStatusStrip'
import { contextUsageFromSession } from './StudioChatContextRing'
import { StudioChatQueueBar } from './StudioChatQueueBar'
import { StudioChatComposer } from './StudioChatComposer'
import styles from './AgentChatPanel.module.css'

type Props = {
  chat: StudioChat
  workspaceId: string
  /** 面板顶部插槽（会话管理条等）。job 排查不传——会话自动创建，不暴露选择。 */
  header?: ReactNode
  /** composer 工具行注入执行配置芯片（权限模式/模型/思考档位，#658/#695 R4；
   * #795 收尾起 studio / 定制预览 / job 排查三条线都传——chips 常驻所有
   * agent 对话界面）。 */
  showAgentConfig?: boolean
  /** 强制配置芯片只读（#801 codex 轮 4 P2）：排查 bootstrap 在途时，chips
   * 展示的是会话记忆恢复的历史会话——不禁用的话变更会打到历史会话 ID，
   * 新建会话仍用原配置。 */
  configReadOnly?: boolean
  allowAuthoring?: boolean
  allowPermissionApprovals?: boolean
  readOnly?: boolean
  inputLocked?: boolean
  inputLockReason?: string
  /** 消息列表与运行条之间的插槽（job 排查的动作确认卡区）。 */
  actionArea?: ReactNode
  /** 无激活会话时的占位内容。 */
  emptyState: ReactNode
  /** 会话引导失败条（琥珀，带重试按钮）；展示期间压制 actionError 条。 */
  bootstrapError?: { message: string; onRetry: () => void } | null
  /** chat.actionError 错误条色调：error=红（默认）/ warning=琥珀。 */
  actionErrorTone?: 'error' | 'warning'
  /** 输入禁用文案：无会话 / 会话已关闭两种。 */
  noSessionReason: string
  closedReason: string
  /** 布局变体类（对话框场景补 gap / min-height 等）。 */
  className?: string
  onApplyWorkflowDraft: (yaml: string) => void
  onSelectNode?: (nodeKey: string) => void
}

/** 三处 agent 对话界面共用的对话骨架（#695）：消息列表 + 队列详情行 +
 * composer 输入卡片（状态行经 statusSlot 收进卡内、上下文用量为工具行圆环；
 * #695 R3 由 ContextMeter/RunBar/ResumeBar 收敛，R4 composer 一体化；#787
 * 取消按钮从状态行移到工具行发送/排队按钮旁，仅运行中显示），发送队列在此
 * 内部接线（busy 时发送入队而非直发撞后端单 turn 原子认领的 409）。差异点
 * 全部经插槽/参数注入；agent 列表守卫与各载体的治理面（发布/归档等）留在
 * 调用方。
 * #796 R3：composer chips 常驻——无激活会话时回落该 workspace 最近一个有
 * 配置面的历史会话只读展示（readOnly；切换锚定真实会话，回落会话不可改）。 */
export function AgentChatPanel(props: Props) {
  const { chat } = props
  // busy（运行中）不再禁用输入：发送会进入前端队列（见 useStudioChatQueue）。
  // #694：压缩窗口内禁用——此刻发出的消息会被 agent 静默排队后丢弃；队列
  // 门控与重发同样吃 compacting（#694 review P2-a）。
  const compacting = chat.session?.compacting ?? false
  const queue = useStudioChatQueue(
    chat.busy,
    compacting,
    chat.activeSessionId,
    chat.send
  )
  const inputDisabled =
    !chat.session ||
    chat.closed ||
    compacting ||
    props.readOnly === true ||
    props.inputLocked === true
  const disabledReason = props.inputLocked
    ? (props.inputLockReason ?? '当前操作完成后即可发送')
    : props.readOnly
      ? '当前 effective_role=viewer，仅可读取会话'
      : !chat.session
        ? props.noSessionReason
        : chat.closed
          ? props.closedReason
          : compacting
            ? '正在压缩上下文，完成后即可发送'
            : null
  // #796 R3 chips 常驻：无激活会话时回落最近一个有配置面的历史会话
  // （agentConfigView 可见性判定），只读展示。
  const fallbackSession =
    chat.session === null
      ? (chat.sessions.find((s) => agentConfigView(s).visible) ?? null)
      : null

  return (
    <div
      className={
        props.className
          ? `${styles.chatPanel} ${props.className}`
          : styles.chatPanel
      }
    >
      {props.header}
      {props.bootstrapError && (
        <div className={styles.statusWarning} role="alert">
          {props.bootstrapError.message}
          <button
            type="button"
            className={styles.statusRetry}
            onClick={props.bootstrapError.onRetry}
          >
            重试
          </button>
        </div>
      )}
      {chat.actionError && !props.bootstrapError && (
        <div
          className={
            props.actionErrorTone === 'warning'
              ? styles.statusWarning
              : styles.statusError
          }
          role="alert"
        >
          {chat.actionError}
        </div>
      )}
      {chat.activeSessionId === null ? (
        <div className={styles.emptyState}>{props.emptyState}</div>
      ) : (
        <StudioChatMessageList
          chat={chat}
          workspaceId={props.workspaceId}
          allowAuthoring={props.allowAuthoring ?? true}
          allowPermissionApprovals={props.allowPermissionApprovals ?? true}
          readOnly={props.readOnly ?? false}
          onApplyWorkflowDraft={props.onApplyWorkflowDraft}
          onSelectNode={props.onSelectNode}
        />
      )}
      {props.actionArea}
      {/* 状态行收进 composer 卡内（statusSlot）；队列详情行仅非空时出现。 */}
      <StudioChatQueueBar queue={queue} />
      <StudioChatComposer
        busy={chat.busy}
        disabled={inputDisabled}
        disabledReason={disabledReason}
        onSend={queue.submit}
        config={
          props.showAgentConfig
            ? {
                workspaceId: props.workspaceId,
                session: chat.session ?? fallbackSession,
                readOnly:
                  props.configReadOnly === true ||
                  props.readOnly === true ||
                  props.inputLocked === true ||
                  (chat.session === null && fallbackSession !== null),
              }
            : undefined
        }
        statusSlot={<AgentChatStatusStrip chat={chat} queue={queue} />}
        usage={contextUsageFromSession(chat.session)}
        compacting={compacting}
        onCancel={
          !props.readOnly && chat.busy && chat.session?.status
            ? // 渲染时绑定会话 id（#962）：旧回调不得取消新会话的轮次。
              () => void chat.cancel(chat.activeSessionId ?? undefined)
            : undefined
        }
      />
    </div>
  )
}
