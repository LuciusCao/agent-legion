import { useEffect } from 'react'
import { AppShell } from '../../../layouts/AppShell'
import { useSettingStore } from '../../../stores/settingStore'
import { StudioChatPanel } from './StudioChatPanel'
import styles from './StudioMemberChatPage.module.css'

const ignoreDraft = () => undefined

export function StudioMemberChatPage({ workspaceId }: { workspaceId: string }) {
  const setWorkspaceId = useSettingStore((state) => state.setWorkspaceId)
  useEffect(() => {
    setWorkspaceId(workspaceId)
  }, [setWorkspaceId, workspaceId])

  return (
    <AppShell>
      <main className={styles.page}>
        <header className={styles.header}>
          <div>
            <h1>Studio Agent</h1>
            <p>对话、跨 Workspace 只读与完整会话人工确认</p>
          </div>
          <span>member · 无 Home authoring</span>
        </header>
        <div className={styles.chat}>
          <StudioChatPanel memberMode onApplyWorkflowDraft={ignoreDraft} />
        </div>
      </main>
    </AppShell>
  )
}
