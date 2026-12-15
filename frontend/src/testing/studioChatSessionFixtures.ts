import type { StudioChatSessionRecord } from '../features/workflowStudio/chat/studioChatApi'

export function makeStudioChatSession(
  overrides: Partial<StudioChatSessionRecord> = {}
): StudioChatSessionRecord {
  return {
    id: 'session-1',
    workspace_id: 'home',
    home_workspace_id: 'home',
    home_generation: 1,
    user_id: 'user-1',
    agent_id: 'kimi',
    title: '跨 Workspace 会话',
    status: 'idle',
    acp_session_id: 'acp-1',
    capability_snapshot: {},
    allow_all_permissions: false,
    compacting: false,
    mcp_status: 'unknown',
    selected_node_key: null,
    error_detail: '',
    created_at: '2026-12-15T00:00:00Z',
    updated_at: '2026-12-15T00:00:00Z',
    closed_at: null,
    ...overrides,
  }
}
