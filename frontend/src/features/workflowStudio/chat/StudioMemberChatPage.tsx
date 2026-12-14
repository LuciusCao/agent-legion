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
            <p>对话、跨 Workspace 读取与操作确认</p>
          </div>
          <span>成员 · 按 Workspace 权限操作</span>
        </header>
        <div className={styles.chat}>
          <StudioChatPanel memberMode onApplyWorkflowDraft={ignoreDraft} />
        </div>
      </main>
    </AppShell>
  )
}
