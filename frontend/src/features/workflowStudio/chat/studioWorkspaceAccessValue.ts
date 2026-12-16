import type { UseQueryResult } from '@tanstack/react-query'
import type {
  StudioAccessibleWorkspace,
  StudioAccessibleWorkspacesResponse,
} from '../../../api/studioAgentWorkspace'
import type { StudioChatSessionRecord } from './studioChatApi'
import type { useStudioHomeSwitch } from './useStudioHomeSwitch'

export type StudioWorkspaceAccess = {
  homeWorkspace: StudioAccessibleWorkspace | null
  homeWorkspaceName: string
  targets: StudioAccessibleWorkspace[]
  homeRole: StudioAccessibleWorkspace['effective_role'] | null
  canChat: boolean
  isLoading: boolean
  isFetching: boolean
  error: Error | null
  discoveryReady: boolean
  interactionLocked: boolean
  activeConfirmationId: string | null
  switchingWorkspaceId: string | null
  switchError: Error | null
  switchHome: (workspaceId: string) => Promise<void>
  roleFor: (workspaceId: string) => string | null
  nameFor: (workspaceId: string) => string
  canRequest: (workspaceId: string) => boolean
  canSwitchHome: (workspaceId: string) => boolean
  refresh: () => Promise<
    UseQueryResult<StudioAccessibleWorkspacesResponse, Error>
  >
  enableDiscovery: () => void
  setActiveConfirmationId: (requestId: string | null) => void
}

export function buildStudioWorkspaceAccess({
  workspaceId,
  session,
  data,
  error,
  isError,
  isLoading,
  isFetching,
  enabled,
  activeConfirmationId,
  homeSwitch,
  refresh,
  enableDiscovery,
  setActiveConfirmationId,
}: {
  workspaceId: string
  session: StudioChatSessionRecord | null
  data: StudioAccessibleWorkspacesResponse | undefined
  error: Error | null
  isError: boolean
  isLoading: boolean
  isFetching: boolean
  enabled: boolean
  activeConfirmationId: string | null
  homeSwitch: ReturnType<typeof useStudioHomeSwitch>
  refresh: StudioWorkspaceAccess['refresh']
  enableDiscovery: () => void
  setActiveConfirmationId: (requestId: string | null) => void
}): StudioWorkspaceAccess {
  const loaded = data?.workspaces ?? []
  const homeId =
    data?.home_workspace_id ?? session?.home_workspace_id ?? workspaceId
  const home = isError
    ? null
    : (loaded.find((workspace) => workspace.id === homeId) ?? null)
  const rolesReady = !isLoading && !isFetching && !isError
  const ready = Boolean(home && rolesReady)
  const roleFor = (targetId: string) =>
    rolesReady
      ? (loaded.find((workspace) => workspace.id === targetId)
          ?.effective_role ?? null)
      : null
  const canRequest = (targetId: string) => {
    const role = roleFor(targetId)
    return role === 'editor' || role === 'admin'
  }
  return {
    homeWorkspace: home,
    homeWorkspaceName:
      loaded.find((workspace) => workspace.id === homeId)?.name ?? homeId,
    targets: isError
      ? []
      : loaded.filter((workspace) => workspace.id !== homeId),
    homeRole: home?.effective_role ?? null,
    canChat: ready && home?.effective_role !== 'viewer',
    isLoading,
    isFetching,
    error,
    discoveryReady: rolesReady,
    interactionLocked:
      enabled &&
      (!ready ||
        isFetching ||
        isError ||
        activeConfirmationId !== null ||
        homeSwitch.switchingWorkspaceId !== null),
    activeConfirmationId,
    ...homeSwitch,
    roleFor,
    nameFor: (targetId) =>
      loaded.find((workspace) => workspace.id === targetId)?.name ?? targetId,
    canRequest,
    canSwitchHome: (targetId) =>
      Boolean(
        session &&
        session.status === 'idle' &&
        rolesReady &&
        activeConfirmationId === null &&
        homeSwitch.switchingWorkspaceId === null &&
        canRequest(targetId)
      ),
    refresh,
    enableDiscovery,
    setActiveConfirmationId,
  }
}
