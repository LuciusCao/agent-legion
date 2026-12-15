import {
  createContext,
  useCallback,
  useContext,
  useMemo,
  useState,
  type ReactNode,
} from 'react'
import { useQuery, type UseQueryResult } from '@tanstack/react-query'
import {
  fetchStudioAccessibleWorkspaces,
  type StudioAccessibleWorkspace,
  type StudioAccessibleWorkspacesResponse,
} from '../../../api/studioAgentWorkspace'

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
  roleFor: (workspaceId: string) => string | null
  nameFor: (workspaceId: string) => string
  canRequest: (workspaceId: string) => boolean
  refresh: () => Promise<
    UseQueryResult<StudioAccessibleWorkspacesResponse, Error>
  >
  enableDiscovery: () => void
  setActiveConfirmationId: (requestId: string | null) => void
}

const Context = createContext<StudioWorkspaceAccess | null>(null)

export function StudioWorkspaceAccessProvider({
  workspaceId,
  defer = false,
  children,
}: {
  workspaceId: string
  defer?: boolean
  children: ReactNode
}) {
  const [activeConfirmationId, setActiveConfirmationId] = useState<
    string | null
  >(null)
  const [enabled, setEnabled] = useState(!defer)
  const query = useQuery({
    queryKey: ['studio-chat-accessible-workspaces', workspaceId],
    queryFn: ({ signal }) =>
      fetchStudioAccessibleWorkspaces(workspaceId, signal),
    enabled,
    refetchOnWindowFocus: false,
    retry: false,
  })
  const { data, error, isError, isLoading, isFetching, refetch } = query
  const refresh = useCallback(() => refetch(), [refetch])
  const value = useMemo<StudioWorkspaceAccess>(() => {
    const loaded = data?.workspaces ?? []
    const home = isError
      ? null
      : (loaded.find((workspace) => workspace.id === workspaceId) ?? null)
    const ready = Boolean(home && !isLoading && !isFetching && !isError)
    const roleFor = (targetId: string) =>
      ready
        ? (loaded.find((workspace) => workspace.id === targetId)
            ?.effective_role ?? null)
        : null
    return {
      homeWorkspace: home,
      homeWorkspaceName:
        loaded.find((workspace) => workspace.id === workspaceId)?.name ??
        workspaceId,
      targets: isError
        ? []
        : loaded.filter((workspace) => workspace.id !== workspaceId),
      homeRole: home?.effective_role ?? null,
      canChat: ready && home?.effective_role !== 'viewer',
      isLoading,
      isFetching,
      error,
      discoveryReady: ready,
      interactionLocked:
        enabled && (isFetching || isError || activeConfirmationId !== null),
      activeConfirmationId,
      roleFor,
      nameFor: (targetId) =>
        loaded.find((workspace) => workspace.id === targetId)?.name ?? targetId,
      canRequest: (targetId) => {
        const role = roleFor(targetId)
        return role === 'editor' || role === 'admin'
      },
      refresh,
      enableDiscovery: () => setEnabled(true),
      setActiveConfirmationId,
    }
  }, [
    activeConfirmationId,
    enabled,
    data,
    error,
    isError,
    isFetching,
    isLoading,
    refresh,
    workspaceId,
  ])

  return <Context.Provider value={value}>{children}</Context.Provider>
}

export function useOptionalStudioWorkspaceAccess(): StudioWorkspaceAccess | null {
  return useContext(Context)
}

export function useStudioWorkspaceAccess(): StudioWorkspaceAccess {
  const value = useContext(Context)
  if (!value) {
    throw new Error('Studio workspace access provider is missing')
  }
  return value
}
