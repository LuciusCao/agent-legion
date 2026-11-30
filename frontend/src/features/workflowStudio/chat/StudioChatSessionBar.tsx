import { createPortal } from 'react-dom'
import type {
  StudioChatAgentOption,
  StudioChatSessionRecord,
} from './studioChatApi'
import { useDockTitleSlot } from '../../agentPanelDock/dockTitleSlot'
import { StudioChatSessionMenu } from './StudioChatSessionMenu'
import styles from './StudioChatPanel.module.css'

type Props = {
  agents: StudioChatAgentOption[]
  sessions: StudioChatSessionRecord[]
  selectedAgentId: string
  activeSessionId: string | null
  onSelectAgent: (agentId: string) => void
  onSelectSession: (sessionId: string) => void
  onNewChat: () => void
  newChatDisabled: boolean
  /** 会话管理（#872）：改名 / 删除，失败 reject 由会话菜单行内展示。 */
  onRenameSession?: (sessionId: string, title: string) => Promise<void>
  onDeleteSession?: (sessionId: string) => Promise<void>
  /** 会话归档（#924）：主整理操作（可恢复）；归档视图列表与取消归档。 */
  archivedSessions?: StudioChatSessionRecord[]
  onArchiveSession?: (sessionId: string) => Promise<void>
  onUnarchiveSession?: (sessionId: string) => Promise<void>
  /** 实例对话保留天数（#1041，0 = 未配置，null = 未知）：归档倒计时与清理提示。 */
  retentionDays?: number | null
  placement?: 'dock-title' | 'view-tabs'
}

/** 会话管理条：Agent 选择 + 会话菜单 + 新对话。默认沿用 #825 的 Dock
 * 标题行 portal；Workflow Studio 显式使用 view-tabs，与视图 tabs 同行。 */
export function StudioChatSessionBar(props: Props) {
  const titleSlot = useDockTitleSlot()
  const titleTarget = props.placement === 'view-tabs' ? null : titleSlot
  const className =
    props.placement === 'view-tabs'
      ? styles.sessionBarInViewTabs
      : titleTarget
        ? styles.sessionBarInTitle
        : styles.sessionBar
  const bar = (
    <div className={className} data-testid="studio-chat-session-controls">
      <select
        className={styles.picker}
        aria-label="选择 Agent"
        title="Agent"
        value={props.selectedAgentId}
        onChange={(event) => props.onSelectAgent(event.target.value)}
      >
        {props.agents.map((agent) => (
          <option key={agent.id} value={agent.id}>
            {agent.label}
          </option>
        ))}
      </select>
      <StudioChatSessionMenu
        sessions={props.sessions}
        activeSessionId={props.activeSessionId}
        onSelectSession={props.onSelectSession}
        onRename={props.onRenameSession}
        onDelete={props.onDeleteSession}
        archivedSessions={props.archivedSessions}
        onArchive={props.onArchiveSession}
        onUnarchive={props.onUnarchiveSession}
        retentionDays={props.retentionDays}
        triggerClassName={
          props.placement === 'view-tabs' ? styles.sessionPicker : undefined
        }
      />
      <button
        type="button"
        className={styles.newChat}
        onClick={props.onNewChat}
        disabled={props.newChatDisabled}
      >
        ＋ 新对话
      </button>
    </div>
  )
  return titleTarget ? createPortal(bar, titleTarget) : bar
}
